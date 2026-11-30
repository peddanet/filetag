"""Frame text and frame class from a vision model, with the answers cached per recording.

The picture search asks two questions about one frame (prompts of the
prototype ``aicd_split`` v12): which text is visible, and which kind of
picture it is (announcement card, slide, stage, other). The answers are
kept in a JSON file in the work folder of the recording, so a second run
needs neither the model nor the GPU. The key holds the model name and the
prompt version: answers of one model are never taken for another.

Answers of the prototype (``ocr.json``, ``kind.json``) can be imported once
with the name of the model that gave them.
"""
from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

TEXT_PROMPT = ("Transcribe all text that is visible in this video frame: slide titles, "
               "name banners, captions, logos. Reply with the text only, one item per line. "
               "If there is no text, reply NONE.")
KIND_PROMPT = ("Classify this frame of a conference livestream. Answer with exactly one "
               "word: 'announcement' if it is a static graphic that announces a speaker, "
               "a talk or a break (no live camera picture of the stage), 'slide' if it "
               "shows a presentation slide of the talk, 'stage' if it is a camera picture "
               "of people, 'other' otherwise.")
PROMPT_VERSION = 1
KINDS = ("announcement", "slide", "stage")
LIMITS = {"text": 300, "kind": 20}
CACHE_NAME = "frames.json"
_THINK = re.compile(r"(?s)<think>.*?</think>")

Ask = Callable[[str, bytes, int], str]


class Generator(Protocol):  # pylint: disable=too-few-public-methods
    """The part of :class:`filetag.worker.ollama.OllamaClient` the picture search needs."""

    def generate(self, model: str, prompt: str, options: dict[str, int | float],
                 image: str | None = None, think: bool | None = None,
                 schema: dict[str, Any] | None = None) -> dict[str, Any]:
        """Generate text without streaming (see ``OllamaClient.generate``).

        Args:
            model: Model name.
            prompt: Instruction.
            options: Model options.
            image: Base64 encoded image.
            think: Thinking switch.
            schema: JSON schema of the answer.
        """


def frame_class(answer: str) -> str:
    """Read the frame class from a free answer.

    Args:
        answer: Answer of the model.

    Returns:
        ``announcement``, ``slide``, ``stage`` or ``other``.
    """
    lower = answer.lower()
    return next((word for word in KINDS if word in lower), "other")


class FrameCache:
    """Answers per model, question and second, stored as one JSON file.

    Attributes:
        path: The JSON file.
        answers: Key ``<model>|v<prompt version>|<question>|<second>`` to answer.
        dirty: True when answers were added since the last save.
    """

    def __init__(self, path: Path) -> None:
        """Load the file if it exists.

        Args:
            path: The JSON file.

        Raises:
            ValueError: The file is no JSON object.
        """
        self.path = Path(path)
        self.answers: dict[str, str] = {}
        self.dirty = False
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"{self.path} is no answer cache")
            self.answers = {str(k): str(v) for k, v in data.items()}

    @staticmethod
    def key(model: str, question: str, second: int) -> str:
        """Build the key of one answer.

        Args:
            model: Model name.
            question: ``text`` or ``kind``.
            second: Whole second of the frame.

        Returns:
            The key.
        """
        return f"{model}|v{PROMPT_VERSION}|{question}|{second}"

    def get(self, model: str, question: str, second: int) -> str | None:
        """Look an answer up.

        Args:
            model: Model name.
            question: ``text`` or ``kind``.
            second: Whole second of the frame.

        Returns:
            The answer or None.
        """
        return self.answers.get(self.key(model, question, second))

    def put(self, model: str, question: str, second: int, answer: str) -> None:
        """Store an answer.

        Args:
            model: Model name.
            question: ``text`` or ``kind``.
            second: Whole second of the frame.
            answer: The answer.
        """
        self.answers[self.key(model, question, second)] = answer
        self.dirty = True

    def save(self) -> None:
        """Write the file when answers were added (atomic replace)."""
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(self.path.name + ".part")
        part.write_text(json.dumps(self.answers, indent=1, ensure_ascii=False, sort_keys=True),
                        encoding="utf-8")
        part.replace(self.path)
        self.dirty = False

    def import_prototype(self, folder: Path, model: str) -> tuple[int, int]:
        """Take over the answers of ``aicd_split`` (``ocr.json``, ``kind.json``).

        Answers already in the cache are kept.

        Args:
            folder: Work folder of the prototype.
            model: Name of the model that gave the answers.

        Returns:
            Number of imported text and class answers.

        Raises:
            FileNotFoundError: Neither file exists.
        """
        counts = []
        found = False
        for question, name in (("text", "ocr.json"), ("kind", "kind.json")):
            source = Path(folder) / name
            count = 0
            if source.exists():
                found = True
                for second, answer in json.loads(source.read_text(encoding="utf-8")).items():
                    if self.get(model, question, int(second)) is None:
                        self.put(model, question, int(second), str(answer))
                        count += 1
            counts.append(count)
        if not found:
            raise FileNotFoundError(f"no ocr.json or kind.json in {folder}")
        return counts[0], counts[1]


class FrameModel:
    """Asks the vision model about frames of one recording, through the cache.

    Attributes:
        model: Model name.
        cache: Answer cache.
        image: Function that cuts the JPEG frame of a second.
        ask: Function that sends prompt, JPEG and answer limit to the model.
        asked: Number of questions that went to the model.
    """

    def __init__(self, model: str, cache: FrameCache, image: Callable[[float], bytes], ask: Ask) -> None:
        """Wire the parts.

        Args:
            model: Model name.
            cache: Answer cache.
            image: Function that cuts the JPEG frame of a second.
            ask: Function that sends prompt, JPEG and answer limit to the model.
        """
        self.model = model
        self.cache = cache
        self.image = image
        self.ask = ask
        self.asked = 0

    def _answer(self, question: str, second: float, prompt: str) -> str:
        """Answer one question, from the cache when possible.

        Args:
            question: ``text`` or ``kind``.
            second: Position of the frame.
            prompt: Prompt of the question.

        Returns:
            The answer without a thinking part.
        """
        whole = int(second)
        known = self.cache.get(self.model, question, whole)
        if known is not None:
            return known
        answer = _THINK.sub("", self.ask(prompt, self.image(float(whole)), LIMITS[question])).strip()
        self.asked += 1
        self.cache.put(self.model, question, whole, answer)
        if self.asked % 20 == 0:
            self.cache.save()
        return answer

    def text(self, second: float) -> str:
        """Read the visible text of a frame.

        Args:
            second: Position.

        Returns:
            The text, ``NONE`` when there is none.
        """
        return self._answer("text", second, TEXT_PROMPT)

    def kind(self, second: float) -> str:
        """Classify a frame.

        Args:
            second: Position.

        Returns:
            ``announcement``, ``slide``, ``stage`` or ``other``.
        """
        return frame_class(self._answer("kind", second, KIND_PROMPT))


def ollama_ask(client: Generator, model: str, thinking: bool) -> Ask:
    """Build the question function for an Ollama client.

    Args:
        client: Ollama client.
        model: Model name.
        thinking: True when the model can think; thinking is then switched off
            explicitly (models without the capability get no switch).

    Returns:
        A function ``(prompt, jpeg, limit) -> answer``.
    """
    def ask(prompt: str, jpeg: bytes, limit: int) -> str:
        """Send one frame with a prompt.

        Args:
            prompt: Question.
            jpeg: Frame.
            limit: Most tokens of the answer.

        Returns:
            The answer text.
        """
        reply = client.generate(model, prompt, {"num_predict": limit, "temperature": 0},
                                image=base64.b64encode(jpeg).decode(), think=False if thinking else None)
        return str(reply.get("response", ""))
    return ask
