"""The language of the documents for the client.

A document has two kinds of text. The sentences this tool adds are in the table below. What the plan
says is translated by the agent (`get_client_texts`, `save_client_texts`) and kept in
plans/texts.<language>.json, by the original text: a text that changes needs a new translation, all
others stay. A person reads the document before the client gets it. Translations are not part of the
approved plan.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from copilot.projects.workspace import Project

LANGUAGES = {"ar": "Arabic", "en": "English"}
_ARABIC_WORD = re.compile(r"[\u0600-\u06ff]+")
_LATIN_WORD = re.compile(r"[A-Za-z]+")

ARABIC = {
    # sign-off
    "{client}: what we will build": "{client}: ما سننفّذه",
    "Scope of work, plan v{n}": "نطاق العمل، الإصدار {n} من الخطة",
    "Zoho apps: {apps}": "التطبيقات: {apps}",
    "What you asked for, and what you get": "ما طلبتموه وما ستحصلون عليه",
    "custom development": "تطوير مخصّص",
    "To confirm: {question}": "بانتظار تأكيدكم: {question}",
    "What we need from you": "ما نحتاجه منكم",
    'Access to {service}: somebody with an administrator account there allows the connection "{name}" once. It is used to: {reasons}': 'الوصول إلى {service}: يوافق شخص لديه حساب مدير هناك على الاتصال "{name}" مرة واحدة. الغرض منه: {reasons}',
    "Answers to the open questions below": "إجاباتكم عن الأسئلة المفتوحة أدناه",
    "Not included": "غير مشمول",
    "Open questions": "أسئلة مفتوحة",
    "We need the answers before we build the parts they are about.": "نحتاج إلى الإجابات قبل تنفيذ الأجزاء المتعلقة بها.",
    "Why we ask: {why}": "سبب السؤال: {why}",
    "Possible answers: {options}": "إجابات ممكنة: {options}",
    "Your answer: {line}": "إجابتكم: {line}",
    "Sign-off": "الموافقة",
    "Approved by (client): {line}": "وافق عليه (العميل): {line}",
    "Approved by (implementer): {line}": "وافق عليه (المنفّذ): {line}",
    "Date: {line}": "التاريخ: {line}",
    # test script
    "{client}: test script": "{client}: نموذج الاختبار",
    "Plan v{n}": "الإصدار {n} من الخطة",
    "Please try every line and write down whether it works. If something is wrong, note what you did and what you saw.": "نرجو تجربة كل سطر وكتابة ما إذا كان يعمل. وإذا وجدتم خطأً فاكتبوا ما فعلتموه وما ظهر لكم.",
    "Ref.": "الرقم",
    "What to try": "ما يجب تجربته",
    "Works?": "يعمل؟",
    "Remarks": "ملاحظات",
    "We will show you this one: {title}": "سنعرض عليكم هذا الجزء بأنفسنا: {title}",
    "Nothing to test yet.": "لا يوجد ما يُختبر بعد.",
    "Result": "النتيجة",
    "Everything works": "كل شيء يعمل",
    "It works, except for the remarks above": "يعمل، باستثناء الملاحظات أعلاه",
    "Tested by: {line}": "اختبره: {line}",
    # change request
    "{client}: change request": "{client}: طلب تغيير",
    "From plan v{old} to v{new}": "من الإصدار {old} إلى الإصدار {new} من الخطة",
    "compared with what was approved on {date}": "مقارنةً بما تمت الموافقة عليه في {date}",
    "Effort: {effort}": "الجهد: {effort}",
    "configuration: {effort}": "الإعداد: {effort}",
    "custom development: {effort}": "التطوير المخصّص: {effort}",
    "{hours} h": "{hours} ساعة",
    "{hours} h more": "زيادة {hours} ساعة",
    "{hours} h less": "نقص {hours} ساعة",
    "no change": "بلا تغيير",
    "New": "جديد",
    "No longer included": "لم يعد مشمولاً",
    "Changed": "تغيّر",
    "{what}: added {values}": "{what}: أُضيف {values}",
    "{what}: removed {values}": "{what}: حُذف {values}",
    "{what}: was {before}, now {now}": "{what}: كان {before}، والآن {now}",
    "nothing": "لا شيء",
    "yes": "نعم",
    "no": "لا",
    "New questions": "أسئلة جديدة",
    "Answered, or no longer needed": "أُجيب عنها أو لم تعد لازمة",
    "Nothing that gets built changes.": "لا يتغيّر شيء مما سيُنفَّذ.",
    # parts of an item that can change
    "name": "الاسم",
    "options": "الخيارات",
    "type": "النوع",
    "required": "إلزامي",
    "starts when": "يبدأ عندما",
    "condition": "الشرط",
    "actions": "الإجراءات",
    "copied fields": "الحقول المنقولة",
    "order lines": "بنود الطلب",
    "set up": "الإعداد",
    "layout": "التخطيط",
    "purpose": "الغرض",
    "access": "الصلاحيات",
    "place": "المكان",
    "tests": "الاختبارات",
    "fields": "الحقول",
    "lists": "القوائم",
}  # fmt: skip


def language_of(text: str) -> str | None:
    """None: no words, such as '>= 0'. An Arabic sentence can be full of English product names."""
    arabic, latin = len(_ARABIC_WORD.findall(text)), len(_LATIN_WORD.findall(text))
    if not arabic and not latin:
        return None
    return "ar" if arabic * 3 >= max(latin, 1) else "en"


class Say:
    """Writes a document in one language, and remembers which texts of the plan were used."""

    def __init__(self, lang: str = "en", texts: dict[str, str] | None = None) -> None:
        if lang not in LANGUAGES:
            raise ValueError(f"no documents in {lang!r}: choose one of {', '.join(LANGUAGES)}")
        self.lang, self.texts = lang, texts or {}
        self.used: list[str] = []

    def __call__(self, text: str, **values: object) -> str:
        """A sentence of this tool."""
        return (ARABIC.get(text, text) if self.lang == "ar" else text).format(**values)

    def plan(self, text: str) -> str:
        """A text of the plan."""
        if language_of(text) not in (self.lang, None) and text not in self.used:
            self.used.append(text)
        return self.texts.get(text, text)

    def list(self, parts: Iterable[str]) -> str:
        # the mark after the Arabic comma keeps names and numbers behind it in reading order
        return ("،\u200f " if self.lang == "ar" else ", ").join(parts)

    @property
    def missing(self) -> list[str]:
        return [t for t in self.used if t not in self.texts]


def _path(project: Project, lang: str):
    return project.plans_dir / f"texts.{lang}.json"


def load_texts(project: Project, lang: str) -> dict[str, str]:
    path = _path(project, lang)
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def save_texts(project: Project, lang: str, new: dict[str, str]) -> None:
    texts = load_texts(project, lang) | new
    _path(project, lang).write_text(json.dumps(texts, ensure_ascii=False, indent=2), "utf-8")


def lost(source: str, translated: str) -> list[str]:
    """Numbers and ids of a text that its translation doesn't have. Can be right ("2 days" is one
    word in Arabic), so it is a hint to look."""
    digits = translated.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
    there = set(re.findall(r"[A-Z]-\d{3,}|\d+(?:[.,:]\d+)*", digits))
    return [x for x in re.findall(r"[A-Z]-\d{3,}|\d+(?:[.,:]\d+)*", source) if x not in there]
