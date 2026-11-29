"""Comment cleaning and spam detection. Emojis are kept and converted to words
(":red_heart:" -> "red heart") because they carry sentiment."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

import emoji

URL_RE = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|pk|net|org|ly|io|me|co)(?:/\S*)?\b)", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@[\w.\-]+")
TIMESTAMP_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
REPEAT_CHAR_RE = re.compile(r"(.)\1{3,}")
WS_RE = re.compile(r"\s+")
PK_PHONE_RE = re.compile(r"(?:\+92|0092|\b0)3\d{2}[\s\-]?\d{7}\b")

SPAM_PATTERNS = re.compile(
    r"subscribe (?:to )?my channel|check (?:out )?my channel|visit my channel|sub ?4 ?sub|"
    r"whatsapp (?:me|us|number|no)|telegram|earn (?:money|\$|rs)|work from home|"
    r"crypto|bitcoin|forex|investment plan|click (?:the )?link|dm (?:me|us) (?:for|to)|"
    r"free (?:iphone|gift card)|onlyfans|promo code|order now (?:at|on)|cash ?app",
    re.IGNORECASE,
)


@dataclass
class CleanResult:
    text: str              # demojized cleaned text (stored in comments.clean_text)
    text_raw_emoji: str    # cleaned text with emoji characters kept
    is_spam: bool
    spam_reason: str | None = None


def demojize(text: str) -> str:
    out = emoji.demojize(text, delimiters=(" ", " "))
    # ":smiling_face_with_heart-eyes:" -> "smiling face with heart eyes"
    return re.sub(r"(?<=\w)[_\-](?=\w)", " ", out)


def clean_comment(raw: str) -> CleanResult:
    text = html.unescape(raw or "")
    had_url = bool(URL_RE.search(text))
    spam_reason = None
    if SPAM_PATTERNS.search(text):
        spam_reason = "promo phrase"
    elif PK_PHONE_RE.search(text):
        spam_reason = "phone number"

    text = URL_RE.sub(" ", text)
    text = MENTION_RE.sub(" ", text)
    text = TIMESTAMP_RE.sub(" ", text)
    text = REPEAT_CHAR_RE.sub(r"\1\1\1", text)      # "sooooo" -> "sooo"
    text = WS_RE.sub(" ", text).strip()

    if not text:
        spam_reason = spam_reason or ("link only" if had_url else "empty")
    elif had_url and len(text) < 15 and not emoji.emoji_count(text):
        spam_reason = spam_reason or "link with no content"

    demoji = WS_RE.sub(" ", demojize(text)).strip()
    return CleanResult(text=demoji, text_raw_emoji=text, is_spam=spam_reason is not None, spam_reason=spam_reason)
