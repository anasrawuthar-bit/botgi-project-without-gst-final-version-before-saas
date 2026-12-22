{
    const card = document.getElementById('smtp-connection');
    if (card) {
        const recipient = card.querySelector('#smtp-test-email-input');
        const button = card.querySelector('#btn-test-smtp-connection');
        const feedback = card.querySelector('#smtp-test-feedback');
        const badge = card.querySelector('#smtp-state');
        const fields = [...card.querySelectorAll('input[name]')];
        const show = (kind, text) => {
            feedback.className = 'alert alert-' + kind + ' small mt-3 mb-0';
            feedback.textContent = text;
        };
        fields.forEach(field => field.addEventListener('input', () => {
            badge.className = 'badge bg-light text-secondary';
            badge.textContent = 'Unsaved changes';
            feedback.className = 'd-none';
        }));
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
            fields.forEach(field => data.set(field.name, field.type === 'checkbox' ? (field.checked ? '1' : '0') : field.value));
            const controls = [...card.querySelectorAll('button,input'), ...document.querySelectorAll('[name=smtp_automation_submit]')].filter(el => !el.disabled);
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
                    show('danger', result.error || 'The test failed. Check the server and sender address.');
                    return;
                }
                badge.className = 'badge rounded-pill bg-success-subtle text-success px-3 py-2';
                badge.textContent = 'Verified · ' + new Date().toLocaleTimeString();
                card.querySelector('[name=password]').value = '';
                show('success', result.message);
            } catch {
                show('warning', 'Delivery could not be confirmed. Check your inbox before retrying.');
            } finally {
                clearTimeout(timer);
                controls.forEach(el => el.disabled = false);
                button.innerHTML = original;
            }
        });
    }
}
