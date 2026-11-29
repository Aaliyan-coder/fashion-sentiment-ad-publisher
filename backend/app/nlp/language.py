"""Language detection for Pakistani YouTube comments:
english | urdu (Nastaliq/Arabic script) | roman_urdu (Urdu in Latin letters) | mixed | unknown.

Script is decided by Unicode ranges; English vs Roman Urdu by lexicons of
frequent words. Words that are ambiguous between the two (is, me, to, main,
the, he, par) are deliberately left out of the Roman Urdu list."""
from __future__ import annotations

import re

import emoji

URDU_CHAR = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
LATIN_CHAR = re.compile(r"[A-Za-z]")
LATIN_WORD = re.compile(r"[a-z]+")

ROMAN_URDU = set("""
hai hain hy hn hay ha nahi nahin nai nhi nahe bohat bohot bahut bht boht bhot buhat acha achha accha acha
achi achhi acchi kya kia kiya kyun kyu kiun ka ki ke ko se sy mein mai mujhe mjhe mujhy hum ham aap ap apka
apki apke apna apni yeh ye wo woh tha thi thay thy kar karo kr krna karna karein kren raha rahi rahe gaya
gayi gai gya hogya hogaya lagta lagti lag lagi kaafi kafi bilkul sirf kapra kapray kapda kapde qeemat
keemat paisa paise paisay mehnga mehenga mehngi mehengi sasta sasti khubsurat khoobsurat pyara pyari pyaara
zabardast behtareen behtreen bekar bekaar bakwas ganda gandi wala wali walay waly sath saath liye liya lia
dikha dikhao dikhaya kahan kab kaise kaisa kesa kesi aur magar lekin phir abhi sab sabse kuch kuchh koi
jab tak tum tou toh bhai bhi behen behn baji jee shukriya mashallah mashaallah masha inshallah yaar yar
hota hoti hote hua hui huwa bana bani banaya liya lena dena dekho dekha dekhna milta milti mila mili
chahiye chahye chaiye zaroor zarur zaror itna itni utna kitna kitni kitne bara bari bada badi chota choti
asal asli naqli dhoka fraud wapas mangwaya mangwayi mangwaya pasand pasnd shukria jazakallah
""".split())

ENGLISH = set("""
the a an and or but is are was were be been being am i you he she it we they my your his her its our
their this that these those of in on at to for from with by about as into like through after over between
out up down very really so too also just not no yes can could will would should do does did have has had
nice good great love loved beautiful amazing awesome best worst bad poor quality price expensive cheap
fabric dress suit colour color design size fit order delivery received thanks thank please what which who
how when where why all any some more most much many one two three new old buy bought wear wore look looks
looking pretty gorgeous elegant lovely perfect worth money value collection
""".split())


def detect_language(text: str) -> str:
    text = emoji.replace_emoji(text or "", replace=" ")
    urdu = len(URDU_CHAR.findall(text))
    latin = len(LATIN_CHAR.findall(text))
    if urdu + latin == 0:
        return "unknown"
    urdu_share = urdu / (urdu + latin)
    if urdu_share >= 0.8:
        return "urdu"
    if urdu_share > 0.2:
        return "mixed"

    words = LATIN_WORD.findall(text.lower())
    ru = sum(1 for w in words if w in ROMAN_URDU)
    en = sum(1 for w in words if w in ENGLISH)
    if ru == 0:
        return "english"
    if en == 0:
        return "roman_urdu"
    ratio = ru / (ru + en)
    if ratio >= 0.6:
        return "roman_urdu"
    if ratio <= 0.25:
        return "english"
    return "mixed"
