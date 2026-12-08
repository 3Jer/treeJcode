"""Provider-independent messages and token usage."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field


class TextBlock(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ThinkingBlock(BaseModel):
    type: Literal["thinking"] = "thinking"
    thinking: str
    signature: str | None = None


type ContentBlock = Annotated[TextBlock | ThinkingBlock, Field(discriminator="type")]


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: list[ContentBlock]

    @classmethod
    def user_text(cls, text: str) -> Self:
        return cls(role="user", content=[TextBlock(text=text)])

    @classmethod
    def assistant_text(cls, text: str) -> Self:
        return cls(role="assistant", content=[TextBlock(text=text)])

    def text_content(self) -> str:
        return "".join(block.text for block in self.content if isinstance(block, TextBlock))

    def thinking_content(self) -> str:
        return "".join(block.thinking for block in self.content if isinstance(block, ThinkingBlock))


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens
