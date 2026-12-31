from .. import security
from .helpers import *  # noqa: F401,F403
from .helpers import (
    _get_permitted_next_url,
    _get_post_login_redirect,
    _get_safe_next_url,
)


def home(request):
    if request.user.is_authenticated and (
        request.user.is_staff or request.user.groups.filter(name='Technicians').exists()
    ):
        return _get_post_login_redirect(request.user)

    context = {
        'total_jobs': JobTicket.objects.count(),
        'total_clients': Client.objects.count(),
        'total_products': Product.objects.count(),
    }
    return render(request, 'job_tickets/home.html', context)


def unauthorized(request):
    return render(request, 'job_tickets/unauthorized.html')


@never_cache
def login_view(request):
    next_url = _get_safe_next_url(request)
    logout_reason = (request.GET.get('reason') or '').strip().lower()
    logout_notice = ''
    logout_notice_level = ''
    if logout_reason == 'session_replaced':
        logout_notice = 'You were logged out because this account signed in on another device.'
        logout_notice_level = 'warning'
    elif logout_reason == 'session_expired':
        logout_notice = 'Your session expired due to inactivity. Please log in again.'
        logout_notice_level = 'secondary'
    elif logout_reason == 'account_disabled':
        logout_notice = 'This user account is disabled. Please contact your administrator.'
        logout_notice_level = 'danger'

    if request.user.is_authenticated:
        permitted_next_url = _get_permitted_next_url(request.user, next_url)
        if permitted_next_url:
            return redirect(permitted_next_url)
        return _get_post_login_redirect(request.user)

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')

        candidate=security.resolve(username)
        cache_key=security.account_key(candidate,username)
        attempts=cache.get(cache_key,0)
        if security.blocked(request,candidate,username):
            return render(request, 'job_tickets/login.html', {
                'error': 'Too many failed attempts. Please try again in 15 minutes.',
                'locked': True,
                'logout_notice': logout_notice,
                'logout_notice_level': logout_notice_level,
            })

        user = authenticate(request, username=candidate.username if candidate else username, password=password)
        if user and not security.factor(user,request.POST.get('factor')):
            security.fail(request,user,username)
            return render(request,'job_tickets/login.html',dict(error='Enter your current authenticator code and password.',username=username,next=next_url))
        if user is not None:
            if not user.is_active:
                return render(request, 'job_tickets/login.html', {
                    'error': 'This user account is disabled. Please contact your administrator.',
                    'is_disabled': True,
                    'username': username,
                    'next': next_url,
                    'logout_notice': logout_notice,
                    'logout_notice_level': logout_notice_level,
                })
            cache.delete(cache_key)
            login(request, user)
            request.session.set_expiry(settings.SESSION_IDLE_TIMEOUT_SECONDS)
            permitted_next_url = _get_permitted_next_url(user, next_url)
            if permitted_next_url:
                return redirect(permitted_next_url)
            return _get_post_login_redirect(user)

        security.fail(request,candidate,username)
        locked = security.blocked(request,candidate,username)
        return render(request, 'job_tickets/login.html', {
            'error': ('Too many failed attempts. Try again later or use password recovery.'
                      if locked else 'Invalid username or password'),
            'locked': locked,
            'username': username,
            'next': next_url,
            'attempts_left': 4 - attempts,
            'logout_notice': logout_notice,
            'logout_notice_level': logout_notice_level,
        })

    return render(
        request,
        'job_tickets/login.html',
        {
            'next': next_url,
            'logout_notice': logout_notice,
            'logout_notice_level': logout_notice_level,
            'logout_reason': logout_reason,
        },
    )


@never_cache
def logout_view(request):
    request._audit_session_key = request.session.session_key
    request._session_logout_reason = UserSessionActivity.STATUS_LOGGED_OUT
    request._session_was_terminated = True
    logout(request)
    return redirect('home')


def _issue_password_reset_otp(user, workspace=None):
    """Create a hashed 6-digit OTP (with 60s resend cooldown) and send via SMTP."""
    from django.contrib.auth.hashers import make_password
    from ..models import PasswordResetOTP
    from ..utils.email_service import mask_email, send_password_reset_otp_email

    if not security.verified(user):
        return False,'Verify this email before requesting recovery.',''
    email = (user.email or '').strip()
    if not email:
        return False, 'No email address is registered on this account. Please contact your administrator.', ''

    now = timezone.now()
    if PasswordResetOTP.objects.filter(user=user,created_at__gte=now-timedelta(minutes=15)).count()>=3:
        return False,'Recovery request limit reached. Try again later.',''
    recent = PasswordResetOTP.objects.filter(
        user=user,
        created_at__gte=now - timedelta(seconds=60),
    ).first()
    if recent:
        wait_sec = max(1, 60 - int((now - recent.created_at).total_seconds()))
        return False, f'Please wait {wait_sec}s before requesting a new OTP.', mask_email(email)

    otp_code = f"{secrets.randbelow(1000000):06d}"
    PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
    record = PasswordResetOTP.objects.create(
        user=user,
        email=email,
        otp_hash=make_password(otp_code),
        expires_at=now + timedelta(minutes=5),
    )

    ok, msg = send_password_reset_otp_email(user, otp_code, workspace=workspace)
    if not ok:
        record.delete()
        return False, msg, mask_email(email)
    security.log(user,'Recovery code sent')
    return True, msg, mask_email(email)


@never_cache
def forgot_password_view(request):
    """Step 1: Enter username or email to receive a 6-digit reset OTP."""
    if request.user.is_authenticated:
        return _get_post_login_redirect(request.user)

    identifier = ''
    error = ''
    if request.method == 'POST':
        identifier = (request.POST.get('identifier') or '').strip()
        if not identifier:
            error = 'Please enter your username or registered email address.'
        else:
            user=security.resolve(identifier)
            for key in ('pwd_reset_token','pwd_reset_user_id','pwd_reset_masked_email'):
                request.session.pop(key,None)
            if user and user.is_active and security.verified(user):
                membership=user.workspace_memberships.filter(is_active=True).first()
                _issue_password_reset_otp(user,membership.workspace if membership else None)
                request.session['pwd_reset_user_id']=user.pk
            else:
                request.session['pwd_reset_user_id']=-1
            request.session['pwd_reset_masked_email']='your verified email'
            messages.info(request,'If eligible, a recovery code will arrive at your verified address. The code expires in five minutes.')
            return redirect('forgot_password_verify')

    return render(request, 'job_tickets/forgot_password.html', {
        'identifier': identifier,
        'error': error,
    })


@never_cache
@security.transaction.atomic
def forgot_password_verify_view(request):
    """Step 2: Verify the 6-digit OTP sent to the user's masked email."""
    from django.contrib.auth.hashers import check_password
    from ..models import PasswordResetOTP

    user_id = request.session.get('pwd_reset_user_id')
    masked_email = request.session.get('pwd_reset_masked_email', '')
    if not user_id:
        return redirect('forgot_password')

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if not security.verified(user):
        return render(request,'job_tickets/forgot_password_verify.html',dict(masked_email='your verified email',
            error='Unable to verify. Request a new code or contact your administrator.' if request.method=='POST' else ''))

    error = ''
    if request.method == 'POST':
        action = (request.POST.get('action') or 'verify').strip()
        if action == 'resend':
            membership = CompanyUserMembership.objects.filter(user=user).select_related('workspace').first()
            workspace = membership.workspace if membership else getattr(request, 'current_workspace', None)
            ok, msg, masked = _issue_password_reset_otp(user, workspace=workspace)
            if ok:
                messages.success(request, 'Check your verified email for a new code.')
                return redirect('forgot_password_verify')
            error = msg
        else:
            otp_input = ''.join(ch for ch in (request.POST.get('otp') or '') if ch.isdigit())
            record = PasswordResetOTP.objects.select_for_update().filter(user=user, email=user.email, verified_at=None, is_used=False).order_by('-created_at').first()
            if not record:
                error = 'No active OTP found. Please resend a new OTP.'
            elif record.is_expired:
                record.is_used = True
                record.save(update_fields=['is_used'])
                error = 'This OTP has expired. Please request a new OTP.'
            elif record.attempts >= PasswordResetOTP.MAX_ATTEMPTS:
                record.is_used = True
                record.save(update_fields=['is_used'])
                error = 'Too many incorrect attempts. Please request a new OTP.'
            elif len(otp_input) != 6:
                error = 'Please enter the 6-digit OTP.'
            elif not check_password(otp_input, record.otp_hash):
                security.log(user,'Recovery code rejected',request)
                record.attempts += 1
                if record.attempts >= PasswordResetOTP.MAX_ATTEMPTS:
                    record.is_used = True
                    record.save(update_fields=['attempts', 'is_used'])
                    error = 'Too many incorrect attempts. Please request a new OTP.'
                else:
                    record.save(update_fields=['attempts'])
                    remaining = PasswordResetOTP.MAX_ATTEMPTS - record.attempts
                    error = f'Invalid OTP. {remaining} attempt(s) remaining.'
            else:
                token = secrets.token_urlsafe(32)
                record.verified_at = timezone.now()
                record.reset_token = token
                record.save(update_fields=['verified_at', 'reset_token'])
                request.session['pwd_reset_token'] = token
                return redirect('forgot_password_reset')

    return render(request, 'job_tickets/forgot_password_verify.html', {
        'masked_email': masked_email,
        'error': error,
    })


@never_cache
@security.transaction.atomic
def forgot_password_reset_view(request):
    """Step 3: Set a new password after OTP verification."""
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError
    from ..models import PasswordResetOTP

    user_id = request.session.get('pwd_reset_user_id')
    reset_token = request.session.get('pwd_reset_token')
    masked_email = request.session.get('pwd_reset_masked_email', '')
    if not user_id or not reset_token:
        return redirect('forgot_password')

    record = PasswordResetOTP.objects.select_for_update().filter(
        user_id=user_id,
        reset_token=reset_token,
        is_used=False,
        verified_at__isnull=False,
    ).select_related('user').first()
    if not record or record.is_expired or not record.user.is_active or not security.verified(record.user) or record.email != record.user.email:
        request.session.pop('pwd_reset_token', None)
        messages.error(request, 'Your password reset session has expired. Please start again.')
        return redirect('forgot_password')

    error = ''
    if request.method == 'POST':
        new_password = request.POST.get('new_password') or ''
        confirm_password = request.POST.get('confirm_password') or ''
        if not new_password or not confirm_password:
            error = 'Please fill in both password fields.'
        elif new_password != confirm_password:
            error = 'Passwords do not match.'
        else:
            try:
                validate_password(new_password, user=record.user)
            except ValidationError as exc:
                error = ' '.join(exc.messages)
            else:
                user = record.user
                cache.delete(security.account_key(user,''))
                security.revoke(user,None,'others',request)
                user.set_password(new_password)
                user.save(update_fields=['password'])
                record.is_used = True
                record.reset_token = ''
                record.save(update_fields=['is_used', 'reset_token'])
                for k in ('pwd_reset_user_id', 'pwd_reset_masked_email', 'pwd_reset_token'):
                    request.session.pop(k, None)
                messages.success(request, 'Password updated successfully! Please log in with your new password.')
                return redirect('login')

    return render(request, 'job_tickets/forgot_password_reset.html', {
        'masked_email': masked_email,
        'username': record.user.username,
        'error': error,
    })


@login_required
@require_POST
def smtp_send_user_reset_otp_api(request):
    """Admin endpoint from SMTP settings tab to email a password reset OTP to a selected user."""
    denied = _staff_access_required(request, "company_settings")
    if denied:
        return JsonResponse({'ok': False, 'message': 'Permission denied.'}, status=403)

    workspace = getattr(request, 'current_workspace', None)
    user_id = (request.POST.get('user_id') or '').strip()
    if not user_id.isdigit():
        return JsonResponse({'ok': False, 'message': 'Please select a valid user.'}, status=400)

    qs = User.objects.filter(pk=int(user_id), is_active=True)
    if workspace and not request.user.is_superuser:
        qs = qs.filter(workspace_memberships__workspace=workspace)
    target_user = qs.first()
    if not target_user:
        return JsonResponse({'ok': False, 'message': 'User not found in this workspace.'}, status=404)

    ok, msg, masked = _issue_password_reset_otp(target_user, workspace=workspace)
    return JsonResponse({'ok': ok, 'message': msg, 'masked_email': masked}, status=200 if ok else 400)
