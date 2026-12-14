"""Incremental JSON array parser for streaming LLM output."""
import json
import re


class QuestionArrayStream:
    """Scan each arriving character once, decoding only completed objects."""
    def __init__(self):
        self.started = False
        self.finished = False
        self.depth = 0
        self.in_string = False
        self.escape = False
        self.buffer = []
        self.scanned = 0
        self.in_think = False
        self._open_tail = ""
        self._think_tail = ""
        self.parsed_count = 0

    def feed(self, delta: str) -> list[dict]:
        objects = []
        for char in delta:
            self.scanned += 1
            if self.finished:
                continue
            if self.in_think:
                self._think_tail = (self._think_tail + char)[-8:]
                if self._think_tail.lower() == "</think>":
                    self.in_think = False
                    self._think_tail = ""
                    self._open_tail = ""
                continue
            if self.depth == 0:
                self._open_tail = (self._open_tail + char)[-7:]
                if self._open_tail.lower() == "<think>":
                    self.in_think = True
                    self._open_tail = ""
                    self._think_tail = ""
                    continue
                if not self.started:
                    if char == "[":
                        self.started = True
                    continue
                if char == "]":
                    if self.parsed_count > 0:
                        self.finished = True
                    else:
                        self.started = False
                elif char == "{":
                    self.depth = 1
                    self.buffer = [char]
                    self._open_tail = ""
                continue
            self.buffer.append(char)
            if self.escape:
                self.escape = False
            elif char == "\\" and self.in_string:
                self.escape = True
            elif char == '"':
                self.in_string = not self.in_string
            elif not self.in_string:
                if char == "{": self.depth += 1
                elif char == "}":
                    self.depth -= 1
                    if self.depth == 0:
                        try:
                            obj = json.loads("".join(self.buffer))
                            if isinstance(obj, dict):
                                objects.append(obj)
                                self.parsed_count += 1
                        except json.JSONDecodeError:
                            pass  # The full artifact is validated after streaming.
                        self.buffer = []
        return objects


def extract_complete_objects(partial_json: str) -> tuple[list[dict], str]:
    """Extract complete JSON objects from partial streaming output.

    Returns (list of complete objects, remaining unparsed text).
    """
    cleaned = partial_json.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    if not cleaned.startswith("["):
        idx = cleaned.find("[")
        if idx == -1:
            return [], partial_json
        cleaned = cleaned[idx:]

    objects = []
    depth = 0
    in_string = False
    escape = False
    obj_start = -1

    for i, ch in enumerate(cleaned):
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue

        if ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and obj_start >= 0:
                obj_str = cleaned[obj_start:i + 1]
                try:
                    obj = json.loads(obj_str)
                    objects.append(obj)
                except json.JSONDecodeError:
                    pass
                obj_start = -1

    if obj_start >= 0:
        remaining = cleaned[obj_start:]
    elif objects:
        last_close = cleaned.rfind("}")
        remaining = cleaned[last_close + 1:] if last_close >= 0 else ""
    else:
        remaining = partial_json

    return objects, remaining
