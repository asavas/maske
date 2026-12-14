"""Transparency notice for chat interfaces (EU AI Act, Article 50(1)).

Article 50(1) asks that people be informed they are interacting with an AI system,
unless this is obvious. The texts below are drafts; they need legal review before use
with clients (see DESIGN.md).
"""

NOTICES = {
    "tr": {
        "label": "AI asistanı",
        "first_message": (
            "Merhaba, ben bir yapay zekâ asistanıyım. Yanıtlarım otomatik olarak üretilir ve hata "
            "içerebilir. Önemli kararlar için lütfen yetkili bir çalışanla görüşün."
        ),
    },
    "en": {
        "label": "AI assistant",
        "first_message": (
            "Hello, I am an AI assistant. My answers are generated automatically and may contain "
            "mistakes. For important decisions, please talk to a member of staff."
        ),
    },
}


def notice(language: str = "tr") -> dict:
    return NOTICES.get(language, NOTICES["tr"])
