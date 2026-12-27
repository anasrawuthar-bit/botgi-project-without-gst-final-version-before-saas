# Website analytics

Open **Company Settings → Website analytics** on the web or **Dashboard → Settings → Website analytics** on mobile. Staff need reports access. CRM sections also require CRM and CRM reports access. Revenue requires financial reports access. Superusers manage sites and recipients.

## Connect a site

1. Add its exact HTTPS origin under **Manage websites & alerts**. Add a separate origin for each subdomain.
2. Copy the tracking script onto public pages after any required consent. The registered ZynDesk home, status, invoice and receipt pages already include their tags. Do not add a second copy.
3. Allow the ZynDesk origin in the site's script and connection policies. A site key identifies the site and is public. Keep private content out of page labels, campaign names and URL paths.
4. To send enquiries to CRM, add a dedicated form like the one below. The tracker handles the submit and enables the button. Keep the form separate from existing lead integrations to prevent double submission.

```html
<form method="post" data-zyn-enquiry>
  <label>Name <input name="name" required maxlength="150"></label>
  <label>Phone <input name="phone" type="tel" required maxlength="20"></label>
  <label>Enquiry <textarea name="message" required maxlength="1500"></textarea></label>
  <label><input type="checkbox" name="journey" value="yes">
    Share the pages I viewed during this session with the sales team.</label>
  <button type="submit" disabled>Send enquiry</button>
  <output role="status"></output>
</form>
```

The tracker recognizes phone links, WhatsApp links and download attributes. Use data-zyn-click="invoice" on an invoice link and data-zyn-view="estimate" or data-zyn-view="feedback" on visible sections. Clicks indicate intent. They do not verify completion of a file transfer. Use utm_source, utm_medium and utm_campaign for attribution. Use a fixed data-page on the script tag for private or dynamic paths.

## Interpret results

- Online counts distinct browser IDs with a page active within 90 seconds. Activity updates every 30 seconds while visible. Multiple devices or cleared storage can count as different visitors. Visitors are scoped to each site.
- Browser IDs persist for up to 90 days of inactivity. A new session starts after 30 minutes idle. A bounce is a single page session within the selected range. Session time is an estimate from page events and visible heartbeats.
- Dates use India time. Previous counts cover the preceding equal number of days. UTM attribution is session based. Campaign figures group leads created during the selected period by site, source and campaign. Won status is current. Collections include recorded payments on these leads through the selected end date. The CRM payments report instead groups payments by payment date.
- The funnel counts distinct consenting visitors with a page view in the period and an enquiry in the period, then those with a won enquiry. Other enquiries still enter CRM. Journey details cover up to 50 events preceding submission in the same session. The dashboard lists the latest 20 shared journeys.
- Staff are excluded on signed-in ZynDesk pages. On other domains omit the script for staff. Bot filtering is heuristic. Do Not Track and Global Privacy Control suppress browsing events. The analytics tables use per-site hashes and do not store raw IP addresses. Configure database retention and server logging for your organization.
- For approximate geography, use a local Cloudflare tunnel with TRAFFIC_TRUST_EDGE=True. The app accepts country headers only from a loopback peer with CF-Ray and a valid CF-Connecting-IP. Direct LAN requests are excluded. Check the X-Location-Available response header on /traffic.js?check=location via the public hostname. Enable TRAFFIC_EDGE_CITY=True and restart the server only after Cloudflare is configured to overwrite visitor location headers and the check reports city. Coordinates are rounded to whole degrees.

## Alerts

Daily delivery records SMTP and WhatsApp acceptance separately. The scheduler retries missing channels on its next checks, up to four attempts per day. Acceptance does not confirm delivery to the recipient. Keep WhatSender running and paired when using the external bridge.

Site monitoring is opt-in. A running scheduler checks HTTPS every five minutes, alerts after two consecutive failures and reports recovery. Monitoring from the application cannot report a complete outage of its own host. Daily summaries run after 08:00 IST for the previous day. Configure only recipients authorized to see financial totals. The scheduled sender uses the company's SMTP and WhatsApp settings. Provider restrictions on free-form WhatsApp messages still apply.

Traffic alerts flag at least 50 views and twice the previous volume, at least 10 bot events and half the human views, or fewer than one enquiry per 100 visitors with at least 100 visitors. Repeated traffic alerts have a six-hour cooldown.

