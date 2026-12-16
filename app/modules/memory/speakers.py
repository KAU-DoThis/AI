"""Speaker boundaries shared by live memory, idle extraction and recall checks."""
import re

from app.character.profile import PROFILE


_NAME = re.escape(PROFILE.name)
_COACH = re.compile(rf"(?<!\w)(?:너는|넌|네가|니가|너의|너도|너라면|너|{_NAME}(?:는|가|의|도)?)(?!\w)")
_SELF = re.compile(r"(?<!\w)(?:나|난|나는|나도|내가|내|저|저는|제가|제)(?!\w)")
_FAVOR = re.compile(r"좋아|좋더|좋다|좋은|최애|취향|선호|끌리|끌려|끌린")
_FAVORITES = (PROFILE.favorite_song, *PROFILE.favorite_foods, PROFILE.favorite_season)


def about_coach(text: str) -> bool:
    """A second person in a user message is the coach, even without a question mark."""
    return bool(_COACH.search(text))


def user_statement(text: str) -> str:
    """Keep the user's side of a contrast such as '난 A를 좋아해. 넌 B지?'."""
    if not about_coach(text):
        return text
    parts = re.split(r"(?<=[.!?。！？,，])\s*|\n", text)
    return " ".join(part for part in parts if _SELF.search(part) and not about_coach(part)).strip()


def ungrounded_favorite(value: str, source: str) -> bool:
    """A configured favorite can also be a user's, but needs independent evidence."""
    return any(item in value and item not in source for item in _FAVORITES)


def personal_preference(text: str) -> bool:
    return bool(_SELF.search(text) and _FAVOR.search(text))


def choice_words(text: str) -> set[str]:
    """Keep complete choice names when matching a short reply, ignoring Korean particles."""
    words = re.findall(r"[^\W_]+", text.casefold())
    result = set()
    for word in words:
        if _FAVOR.search(word) or _SELF.search(word) or "했" in word:
            continue
        word = re.sub(r"(?<=.)(?:은|는|이|가|을|를|의)$", "", word)
        if word not in {"사용자", "본인", "아까", "정말", "가장", "제일", "조금", "더", "노래", "음악", "음식"}:
            result.add(word)
    return result


def recalls_own_choice(question: str, reply: str, history: list[dict]) -> bool:
    """An earlier first-person choice supports a claim about the speaker only."""
    if _SELF.search(question) or about_coach(reply) or not _FAVOR.search(reply):
        return False
    # Require the actual choice in both messages. Topic words alone are insufficient.
    choices = {word for word in choice_words(reply) if len(word) > 1}
    return any(m["role"] == "assistant" and personal_preference(m["content"])
               and choices & choice_words(m["content"]) for m in history)
