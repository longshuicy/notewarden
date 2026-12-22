"""Read pictures with Apple's built-in Vision framework: on-device text recognition (the Live Text
engine) and photo labels. Nothing to download, nothing leaves the Mac, pictures stay in memory.

Needs the optional extra: uv tool install --editable '.[menubar,vision]' --force
"""

from __future__ import annotations

MIN_LABEL_CONFIDENCE = 0.3
MAX_LABELS = 5
MAX_LINES = 40


class AppleVisionError(Exception):
    pass


def available() -> bool:
    try:
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def read_image(b64: str) -> tuple[list[str], list[str]]:
    """(text lines, photo labels) for one base64 picture. Raises AppleVisionError if Vision fails."""
    try:
        import Foundation
        import objc
        import Vision
    except ImportError as e:
        raise AppleVisionError("Apple Vision isn't installed") from e
    with objc.autorelease_pool():
        data = Foundation.NSData.alloc().initWithBase64EncodedString_options_(b64, 0)
        if data is None:
            raise AppleVisionError("not a picture")
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})
        text = Vision.VNRecognizeTextRequest.alloc().init()
        text.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        text.setUsesLanguageCorrection_(True)
        labels = Vision.VNClassifyImageRequest.alloc().init()
        ok, err = handler.performRequests_error_([text, labels], None)
        if not ok:
            raise AppleVisionError(f"Vision couldn't read the picture ({err.code() if err else '?'})")
        lines = []
        for obs in (text.results() or [])[:MAX_LINES]:
            cands = obs.topCandidates_(1)
            if cands:
                lines.append(str(cands[0].string()))
        found = [str(o.identifier()).replace("_", " ") for o in (labels.results() or [])
                 if o.confidence() >= MIN_LABEL_CONFIDENCE][:MAX_LABELS]
        del data, handler
    return lines, found


class AppleVisionReader:
    """Stands in for an Ollama vision model in vision.read_pictures: same .json(prompt, schema, images)."""

    def json(self, prompt: str, schema: dict | None = None, images: list[str] | None = None) -> dict:
        from .ollama import OllamaError

        lines, labels = [], []
        for b64 in images or []:
            try:
                ln, lb = read_image(b64)
            except AppleVisionError as e:
                raise OllamaError(str(e)) from e  # read_pictures treats it like a model that failed
            lines += ln
            labels += [x for x in lb if x not in labels]
        shows = ("A picture of: " + ", ".join(labels[:MAX_LABELS]) + ".") if labels else ""
        return {"text": " ".join(lines)[:600], "shows": shows}
