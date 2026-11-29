"""Ad publisher: copy a video from Cloudflare R2 to the connected YouTube channel.

security.py  admin sessions + encryption of stored Google credentials
r2.py        Cloudflare R2 (S3 API): list, inspect, ranged reads, preview links
oauth.py     Google OAuth 2.0 (connect a channel, refresh access tokens)
uploader.py  YouTube resumable-upload protocol (chunked, resumable, retried)
service.py   upload queue in Postgres + the runner thread that works through it
"""
