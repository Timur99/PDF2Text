from backend.engines.base import OCREngine, OCRPageOutput
from backend.engines.indra import IndraOCREngine
from backend.engines.paddle import PaddleOCREngine
from backend.engines.vision import AppleVisionEngine


def default_engines() -> list[OCREngine]:
    """Движки в порядке приоритета для режима «Авто».

    Vision первый: встроен в macOS, ничего не весит в бандле, в 16 раз быстрее
    PaddleOCR и лучше держит порядок чтения на многоколоночных страницах
    (замер 26.08.2026, см. `docs/DECISIONS.md`). Indra второй: на замере
    03.12.2026 (`docs/OCR_MODELS_EVALUATION.md`) почти дотянула до Vision по
    точности на русском при 0.6 с/страницу на CPU и 76 МБ весов — это основной
    запасной движок, в том числе вне macOS. PaddleOCR — последний резерв.
    """
    return [AppleVisionEngine(), IndraOCREngine(), PaddleOCREngine()]


__all__ = [
    "OCREngine",
    "OCRPageOutput",
    "IndraOCREngine",
    "PaddleOCREngine",
    "AppleVisionEngine",
    "default_engines",
]
