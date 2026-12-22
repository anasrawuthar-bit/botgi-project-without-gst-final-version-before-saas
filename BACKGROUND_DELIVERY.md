# Background delivery

## Production setup

1. Install the updated Python requirements. Run `python manage.py migrate` against the target database before enabling subscriptions.
2. Set `WEB_PUSH_KEY` to a persistent private file path outside the public web root. Run `python manage.py setup_web_push` once. Keep the same key across deploys and share it securely between the web and worker processes. Replacing it requires new browser subscriptions.
3. Serve the site over HTTPS with the service worker at `/work-sw.js`. Keep authenticated session responses out of shared caches.
4. Run one supervised `python manage.py run_delivery_worker` process alongside the production web service. Give it the same database, settings, key and Firebase credentials. Configure automatic restart and log collection. Django's development server already starts these schedulers.
5. Test the workspace SMTP account with an authorized mailbox and confirm receipt before enabling daily reports. Check the recipients and scheduled time separately. A successful SMTP submission confirms acceptance by the server. Check provider delivery logs for bounces.
6. Install the updated mobile build. Configure Firebase for the target application and Apple push credentials for iOS. Allow notifications and any requested alarm permissions. In the browser, enable background alerts in the chat sound settings.

## Release checks

Use a test workspace and keep the account signed in. Queue a message with an attachment and a task edit offline. Close the app or tab, reconnect, and inspect the result from a second device before reopening. Confirm one upload and one edit. Repeat with a different signed-in account and verify that the first account's work stays isolated.

Set a future alarm, move it to a new time, and check that only the new reminder fires. Repeat with a cancelled alarm. Check notification taps with the app closed.

Background work needs network access and a valid session. Mobile scheduling depends on the operating system. Force-stopping the app can suspend work. Browsers without Background Sync may need the site reopened to send queued changes. Keep browser storage intact until changes are delivered.
