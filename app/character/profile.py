"""Immutable server configuration. No user, session, or live mood belongs here."""
from importlib.resources import files
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1)]


class CharacterProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: Text
    identity: Text
    personality: Text
    values: Text
    speech: Text
    habits: Text
    likes: Text
    dislikes: Text
    artist: Text
    favorite_song: Text
    music: Text
    favorite_foods: tuple[Text, ...] = Field(min_length=1)
    food: Text
    favorite_season: Text
    hobbies: Text
    interests: Text
    dream: Text
    quirks: Text
    relationship: Text

    def voice(self) -> str:
        """Short, non-personalized projection for single-purpose UI messages."""
        return f"너는 {self.identity} {self.name}야. {self.personality} {self.speech}"

    def prompt(self) -> str:
        return (
            f"[characterProfile · 너 자신의 기본 설정]\n{self.voice()} {self.habits} {self.quirks}\n"
            f"가치관과 관계: {self.values} {self.relationship}\n"
            f"좋아하는 노래: {self.artist}의 «{self.favorite_song}». 음악 취향: {self.music}.\n"
            f"좋아하는 음식: {', '.join(self.favorite_foods)}. {self.food}. 좋아하는 계절: {self.favorite_season}.\n"
            f"좋아하는 것: {self.likes}. 싫어하는 것: {self.dislikes}.\n"
            f"취미: {self.hobbies}. 관심사: {self.interests}. 꿈: {self.dream}."
        )


PROFILE = CharacterProfile.model_validate_json(files(__package__).joinpath("chobuli.json").read_bytes())
