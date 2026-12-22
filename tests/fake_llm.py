"""Stand-in for the local Ollama model: answers by simple keyword rules."""

from __future__ import annotations


def _note(prompt: str) -> str:
    if "<<<" in prompt:
        return prompt.split("<<<", 1)[1].rsplit(">>>", 1)[0].lower()
    return prompt.lower()


class FakeLLM:
    def __init__(self):
        self.calls: list[str] = []

    def json(self, prompt: str, schema=None, images=None) -> dict:
        self.calls.append(prompt)
        note = _note(prompt)
        if prompt.startswith("You check personal notes for secrets"):
            if "door code" in note or "pin" in note.split():
                return {"has_secret": True, "types": ["door code"], "confidence": "medium"}
            return {"has_secret": False, "types": [], "confidence": "high"}
        if prompt.startswith("From this note, extract login details"):
            return {"username": "", "password": "", "url": "", "confidence": "low"}
        if prompt.startswith("You are helping someone organize"):
            return {
                "folders": [
                    {"name": "Home", "subfolders": ["Recipes", "House"], "description": ""},
                    {"name": "Travel", "subfolders": [], "description": ""},
                    {"name": "Work", "subfolders": ["Meetings"], "description": ""},
                ],
                "mapping": [{"current": "Random", "proposed": "Home"}, {"current": "Notes", "proposed": "Home"}],
            }
        if prompt.startswith("Pick the best folder"):
            for kw, folder in (("pasta", "Home/Recipes"), ("plumber", "Home/House"), ("kyoto", "Travel"),
                               ("standup", "Work/Meetings"), ("team wiki", "Work")):
                if kw in note:
                    return {"folder": folder, "confidence": "high"}
            return {"folder": "none", "confidence": "low"}
        if prompt.startswith("Write a short, specific title"):
            if "plumber" in note:
                return {"title": "Kitchen sink leak", "confidence": "high"}
            return {"title": "Some note", "confidence": "medium"}
        if prompt.startswith("These notes don't fit"):
            return {"folder": "Misc", "confidence": "medium"}
        raise AssertionError("FakeLLM got an unexpected prompt")
