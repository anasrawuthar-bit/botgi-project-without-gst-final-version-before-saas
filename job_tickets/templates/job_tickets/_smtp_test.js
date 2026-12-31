{
    const card = document.getElementById('smtp-connection');
    if (card) {
        const recipient = card.querySelector('#smtp-test-email-input');
        const button = card.querySelector('#btn-test-smtp-connection');
        const feedback = card.querySelector('#smtp-test-feedback');
        const badge = card.querySelector('#smtp-state');
        const editor = card.querySelector('#smtp-editor');
        const edit = card.querySelector('#smtp-edit');
        const delivery = card.querySelector('#smtp-delivery');
        const test = card.querySelector('#smtp-show-test');
        recipient.disabled = true;
        const revision = card.querySelector('[name=smtp_revision]').value;
        const fields = [...editor.querySelectorAll('input[name]')];
        const reload = () => location.replace("{% url 'company_profile_settings' %}?tab=smtp-settings&refresh=" + Date.now() + '#smtp-settings');
        const initial = edit.textContent;
        const toggleEditor = open => {
            editor.hidden = !open;
            edit.textContent = open ? 'Cancel edit' : initial;
            edit.setAttribute('aria-expanded', String(open));
            fields.forEach(f => f.disabled = !open);
            if (!open) fields.forEach(f => {
                if (f.type === 'checkbox') f.checked = f.defaultChecked;
                else f.value = f.defaultValue;
            });
            if (test) test.hidden = open;
            delivery.hidden = true;
            recipient.disabled = true;
            test?.setAttribute('aria-expanded','false');
        };
        toggleEditor({% if smtp_form.errors %}true{% else %}false{% endif %});
        edit.onclick = () => toggleEditor(editor.hidden);
        const toggleTest = () => {
            delivery.hidden = !delivery.hidden;
            recipient.disabled = delivery.hidden;
            test?.setAttribute('aria-expanded',String(!delivery.hidden));
            if (!delivery.hidden) recipient.focus();
        };
        if (test) test.onclick = toggleTest;
        card.querySelector('#smtp-try').onclick = toggleTest;
        const dialog = card.querySelector('#smtp-confirm');
        if (dialog) {
            card.querySelector('#smtp-unlink').onclick = () => dialog.showModal();
            card.querySelector('#smtp-cancel').onclick = () => dialog.close();
            card.querySelector('#smtp-yes').onclick = async function() {
                this.disabled = true;
                try {
                    const response = await fetch("{% url 'smtp_disconnect' %}", {
                        method:'POST', body:new URLSearchParams({revision,confirm:'disconnect',csrfmiddlewaretoken:'{{ csrf_token|escapejs }}'})
                    });
                    const result = await response.json();
                    if (response.ok && result.ok) return reload();
                    show('danger',result.error || 'Cannot disconnect.');
                } catch { show('warning','Refresh to confirm the connection status.'); }
                finally { dialog.close(); this.disabled = false; }
            };
        }
        const show = (kind, text) => {
            feedback.className = 'alert alert-' + kind + ' small mt-3 mb-0';
            feedback.textContent = text;
        };
        recipient.addEventListener('keydown', event => {
            if (event.key === 'Enter') { event.preventDefault(); button.click(); }
        });
        button.addEventListener('click', async () => {
            if (button.disabled) return;
            if (!recipient.value.trim() || !recipient.reportValidity()) {
                show('warning', 'Enter a valid test recipient.');
                recipient.focus();
                return;
            }
            if (fields.some(field => !field.reportValidity())) return;
            const data = new FormData();
            data.set('test_email', recipient.value.trim());
            data.set('csrfmiddlewaretoken', '{{ csrf_token|escapejs }}');
            data.set('revision',revision);
            if (!editor.hidden) fields.forEach(field => data.set(field.name, field.type === 'checkbox' ? (field.checked ? '1' : '0') : field.value));
            const controls = [...card.querySelectorAll('button,input'), ...document.querySelectorAll('[name=smtp_automation_submit]')].filter(el => !el.disabled);
            const previous = badge.textContent;
            badge.textContent = 'Testing…';
            const original = button.innerHTML;
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 45000);
            try {
                controls.forEach(el => el.disabled = true);
                button.textContent = 'Sending…';
                show('info', 'Waiting for the mail server…');
                const response = await fetch("{% url 'smtp_test_connection_api' %}", {
                    method: 'POST', body: data, signal: controller.signal
                });
                if (response.redirected || response.status === 403) {
                    show('warning', 'Refresh the page and check your sign-in before testing again.');
                    return;
                }
                const result = await response.json();
                if (!response.ok || !result.ok) {
                    if (result.changed === false) {
                        badge.className = 'badge bg-danger';
                        badge.textContent = 'Connection failed';
                    }
                    show('danger', result.error || 'The test failed. Check the server and sender address.');
                    return;
                }
                badge.className = 'badge rounded-pill bg-success-subtle text-success px-3 py-2';
                badge.textContent = 'Verified · ' + new Date().toLocaleTimeString();
                card.querySelector('[name=password]').value = '';
                show('success', result.message);
                reload();
            } catch {
                show('warning', 'Delivery could not be confirmed. Check your inbox before retrying.');
            } finally {
                if (badge.textContent === 'Testing…') badge.textContent = previous;
                clearTimeout(timer);
                controls.forEach(el => el.disabled = false);
                button.innerHTML = original;
            }
        });
    }
}
