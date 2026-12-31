import hashlib
import ipaddress
import json
import secrets
import time
from datetime import timedelta
from urllib.parse import urlencode
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.signals import user_logged_in
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db import transaction
from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from .models import AccountSecurity, SecurityEvent, UserSessionActivity as Device, PasswordResetOTP, SMTPSettings


def unique(user, email, username):
    email = email.strip().lower()
    others = User.objects.exclude(pk=user.pk)
    if email:
        validate_email(email)
        if username.lower()==email:
            raise ValidationError('Choose a username different from your email.')
        if others.filter(email__iexact=email).exists() or others.filter(username__iexact=email).exists():
            raise ValidationError('This email is already in use.')
    if others.filter(email__iexact=username).exists() or others.filter(username__iexact=username).exists():
        raise ValidationError('This username is already in use.')


def verified(user):
    return bool(user and user.email and AccountSecurity.objects.filter(user=user,
        address=user.email.strip().lower(), verified_at__isnull=False).exists()
        and not User.objects.filter(email__iexact=user.email).exclude(pk=user.pk).exists())


def resolve(value):
    value = value.strip()
    exact = User.objects.filter(username=value).first()
    if exact:
        return exact
    users = list(User.objects.filter(username__iexact=value)[:2])
    if users:
        return users[0] if len(users)==1 else None
    user = User.objects.filter(email__iexact=value).first() if '@' in value else None
    return user if verified(user) else None


def ip(request):
    try:
        peer = ipaddress.ip_address(request.META.get('REMOTE_ADDR') or '127.0.0.1')
        if peer.is_loopback and request.headers.get('CF-Ray') and request.headers.get('CF-Connecting-IP'):
            return str(ipaddress.ip_address(request.headers['CF-Connecting-IP']))
        return str(peer)
    except ValueError:
        return None


def log(user, event, request=None):
    if user:
        SecurityEvent.objects.create(user=user,event=event,ip=ip(request) if request else None,
            device=request.headers.get('User-Agent','')[:240] if request else '')


def mail(user, subject, body):
    from .utils.smtp_manager import get_smtp_backend
    workspace = user.workspace_memberships.filter(is_active=True).values_list('workspace_id',flat=True).first()
    smtp = SMTPSettings.objects.filter(workspace_id=workspace).first() or SMTPSettings.objects.filter(workspace=None).first()
    if not smtp:
        return False
    try:
        return bool(EmailMessage('ZynDesk · '+subject,body,smtp.from_email or smtp.username,
            [user.email],connection=get_smtp_backend(smtp)).send())
    except Exception:
        return False


def send_link(pk):
    user = User.objects.filter(pk=pk,is_active=True).first()
    if not user or not user.email or verified(user):
        return False
    address = user.email.strip().lower()
    if User.objects.filter(email__iexact=address).exclude(pk=pk).exists():
        return False
    if not cache.add('verify:'+str(pk)+':'+hashlib.sha256(address.encode()).hexdigest(),1,60):
        return False
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not AccountSecurity.objects.filter(user=user,address=address,verified_at=None).update(
            challenge=digest,sent_at=timezone.now()):
        return False
    base = (settings.PUBLIC_BASE_URL or 'https://dir.anasrawuthar.in').rstrip('/')
    link = base+reverse('confirm_email')+'#'+token
    ok = mail(user,'Verify your email',f'Confirm your email for ZynDesk account {user.username} by opening this link within 24 hours:\n\n{link}\n\nIf you did not request this, ignore this message.')
    log(user,'Verification email sent' if ok else 'Verification delivery failed')
    return ok


@receiver(pre_save,sender=User)
def before_user(sender,instance,raw=False,update_fields=None,**kwargs):
    if raw or (update_fields and not {'email','password','username'} & set(update_fields)):
        return
    old = User.objects.filter(pk=instance.pk).first() if instance.pk else None
    instance._email_changed = not old or (bool(not update_fields or 'email' in update_fields)
        and old.email.strip().lower()!=instance.email.strip().lower())
    instance._password_changed = bool(old and (not update_fields or 'password' in update_fields) and old.password!=instance.password)
    if instance._email_changed or (old and old.username!=instance.username):
        unique(instance,instance.email,instance.username)


@receiver(post_save,sender=User)
def after_user(sender,instance,raw=False,**kwargs):
    if raw:
        return
    if instance.__dict__.pop('_email_changed',False):
        address=instance.email.strip().lower() or None
        AccountSecurity.objects.update_or_create(user=instance,defaults=dict(address=address,
            verified_at=None,challenge='',sent_at=None))
        PasswordResetOTP.objects.filter(user=instance,is_used=False).update(is_used=True)
        if address:
            transaction.on_commit(lambda:send_link(instance.pk),robust=True)
    if instance.__dict__.pop('_password_changed',False):
        log(instance,'Password changed')
        PasswordResetOTP.objects.filter(user=instance,is_used=False).update(is_used=True)
        Device.objects.filter(user=instance,channel=Device.CHANNEL_API,status='active').update(
            status='logged_out',logout_at=timezone.now(),logout_reason='password_changed')
        if verified(instance):
            transaction.on_commit(lambda:mail(instance,'Password changed','Your password was changed. Contact your administrator if this was unexpected.'),robust=True)


@never_cache
def confirm(request):
    result=''
    if request.method=='POST':
        digest=hashlib.sha256(request.POST.get('token','').encode()).hexdigest()
        with transaction.atomic():
            profile=AccountSecurity.objects.select_for_update().filter(challenge=digest,
                user__is_active=True,verified_at=None,sent_at__gte=timezone.now()-timedelta(hours=24)).first()
            result='Invalid or expired link. Request a new link from Account security.'
            if profile and profile.address==profile.user.email.strip().lower() and not User.objects.filter(
                    email__iexact=profile.address).exclude(pk=profile.user_id).exists():
                updated=AccountSecurity.objects.filter(pk=profile.pk,challenge=digest).update(
                    verified_at=timezone.now(),challenge='')
                if updated:
                    log(profile.user,'Email verified',request)
                    result='Email verified. You can now sign in with your email and password.'
    return render(request,'job_tickets/verify_address.html',{'result':result})


def account_key(user,identifier):
    return 'signin:'+('u'+str(user.pk) if user else hashlib.sha256(identifier.lower().encode()).hexdigest())


def blocked(request,user,value):
    return cache.get(account_key(user,value),0)>=5 or cache.get('signin-ip:'+str(ip(request)),0)>=40


def fail(request,user,value):
    for key in (account_key(user,value),'signin-ip:'+str(ip(request))):
        if not cache.add(key,1,900):
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key,1,900)
    log(user,'Login failed',request)


def success(request,user):
    cache.delete(account_key(user,''))
    agent=request.headers.get('User-Agent','')[:240]
    new = not SecurityEvent.objects.filter(user=user,event='Signed in',device=agent).exists()
    log(user,'Signed in',request)
    if new and verified(user) and cache.add('alert:'+str(user.pk),1,3600):
        transaction.on_commit(lambda:mail(user,'New sign-in',f'New browser or app sign-in at {timezone.now():%Y-%m-%d %H:%M UTC}. Review Account security if this was unexpected.'),robust=True)


@receiver(user_logged_in)
def web_login(sender,request,user,**kwargs):
    if request:
        success(request,user)


def cipher():
    from cryptography.fernet import Fernet
    import base64
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('zyn-auth:'+settings.SECRET_KEY).encode()).digest()))


def factor(user,code):
    import pyotp
    profile=AccountSecurity.objects.filter(user=user).first()
    if not profile or not profile.authenticator:
        return True
    step=int(time.time())//30
    secret=cipher().decrypt(profile.authenticator.encode()).decode()
    return pyotp.TOTP(secret).verify(code or '') and bool(AccountSecurity.objects.filter(
        pk=profile.pk,last_step__lt=step,authenticator=profile.authenticator).update(last_step=step))

def devices(user):
    return Device.objects.filter(user=user,status='active').exclude(expires_at__lte=timezone.now())


def revoke(user,current,selected,request):
    query=devices(user).exclude(session_key=current)
    if selected!='others':
        if not str(selected).isdigit():
            return
        query=query.filter(pk=selected)
    with transaction.atomic():
        Session.objects.filter(session_key__in=query.exclude(channel='api').values('session_key')).delete()
        count=query.update(status='logged_out',logout_at=timezone.now(),logout_reason='remote_logout')
        if count:
            log(user,'Remote sign-out',request)


@login_required
@never_cache
def center(request):
    import pyotp
    from .views.helpers import generate_qr_base64
    user=request.user
    profile,_=AccountSecurity.objects.get_or_create(user=user,defaults={'address':user.email.strip().lower() or None})
    current=request.session.session_key
    qr=''
    if request.method=='POST':
        action=request.POST.get('action')
        if action=='resend':
            messages.info(request,'Verification link sent.' if send_link(user.pk) else 'Unable to send. Check the email and SMTP settings or retry in a minute.')
        elif action=='revoke':
            revoke(user,current,request.POST.get('device'),request)
        elif action=='unlock' and user.is_superuser:
            target=User.objects.filter(pk=request.POST.get('target')).first()
            reason=request.POST.get('reason','').strip()
            if target and reason:
                cache.delete(account_key(target,''))
                log(target,('Unlocked by '+user.username+' · '+reason)[:80],request)
        elif action in ('setup','enable','disable') and user.is_superuser:
            if blocked(request,user,'') or not user.check_password(request.POST.get('password','')):
                fail(request,user,'')
                messages.error(request,'Check your password or wait before trying again.')
            elif action=='setup' and not profile.authenticator:
                secret=pyotp.random_base32()
                request.session['enroll_secret']=secret
                qr=generate_qr_base64(pyotp.TOTP(secret).provisioning_uri(user.username,issuer_name='ZynDesk'))
            elif action=='enable' and not profile.authenticator:
                secret=request.session.pop('enroll_secret','')
                if secret and pyotp.TOTP(secret).verify(request.POST.get('code','')):
                    profile.authenticator=cipher().encrypt(secret.encode()).decode()
                    profile.last_step=int(time.time())//30
                    profile.save(update_fields=['authenticator','last_step'])
                    log(user,'Authenticator enabled',request)
                else:
                    messages.error(request,'Invalid code. Start setup again.')
            elif action=='disable' and profile.authenticator:
                if factor(user,request.POST.get('code')):
                    profile.authenticator=''
                    profile.save(update_fields=['authenticator'])
                    log(user,'Authenticator disabled',request)
                else:
                    fail(request,user,'')
                    messages.error(request,'Invalid code.')
        if not qr:
            return redirect('account_security')
    return render(request,'job_tickets/account_security.html',dict(profile=profile,qr=qr,
        devices=devices(user).exclude(session_key=current),events=user.security_events.all()[:50],
        locked=[x for x in User.objects.all() if cache.get(account_key(x,''),0)>=5] if user.is_superuser else []))


@csrf_exempt
@never_cache
@require_http_methods(['GET','POST'])
def mobile(request):
    from .views.helpers import authenticate_mobile_request,decode_mobile_jwt
    auth=request.headers.get('Authorization','')
    if not auth.startswith('Bearer '):
        return JsonResponse({'error':'Sign in required'},status=401)
    user,error=authenticate_mobile_request(request)
    if error is not None:
        return error
    payload,_=decode_mobile_jwt(auth.split()[1])
    key=payload.get('jti')
    message=''
    if request.method=='POST':
        if request.POST.get('action')=='resend':
            message='Verification link sent' if send_link(user.pk) else 'Check your email address or retry in a minute.'
        else:
            revoke(user,key,request.POST.get('device'),request)
    return JsonResponse(dict(email=user.email,verified=verified(user),message=message,
        devices=list(devices(user).exclude(session_key=key).values('id','channel','user_agent','last_activity_at')),
        events=list(user.security_events.values('event','created','ip','device')[:40])))
