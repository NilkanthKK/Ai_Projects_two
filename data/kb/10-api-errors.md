# Common API Errors and Fixes

**Category:** Technical
**Last updated:** 18 Nov 2026

Base URL: `https://api.acmecloud.com/v2`

## Error codes

| Code | Meaning | How to fix |
|---|---|---|
| **400** Bad Request | Request body is wrong or missing fields | Check your JSON and required fields in the API docs |
| **401** Unauthorized | API key missing or wrong | Send the key in the header: `Authorization: Bearer YOUR_API_KEY` |
| **403** Forbidden | Your API key doesn't have permission | Check the key's permissions in **Settings → API Keys** |
| **404** Not Found | Wrong URL or the resource was deleted | Check the endpoint path and resource ID |
| **429** Too Many Requests | You hit the rate limit | Wait and retry. See rate limits below |
| **500** Internal Server Error | Problem on our side | Check https://status.acmecloud.com. If there's no outage, contact support with the `request_id` |
| **503** Service Unavailable | Planned maintenance or overload | Retry after a few minutes |

## Rate limits

| Plan | Requests per minute |
|---|---|
| Free | 10 |
| Starter | 60 |
| Pro | 300 |
| Enterprise | Custom |

When you hit the limit, the response includes a `Retry-After` header that tells you how many seconds to wait.

## Creating a new API key

1. Go to **Settings** → **API Keys**.
2. Click **"Create new key"**.
3. Copy the key immediately — it is shown **only once**.
4. Keys never expire, but you can delete them at any time.

## Reporting an API problem

If you get repeated **500** errors, contact support with:
- The `request_id` from the response header
- The endpoint you called
- The time the error happened (with timezone)
