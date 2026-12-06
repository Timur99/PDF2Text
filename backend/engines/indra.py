"""Indra OCR (Datalab) — CPU-конвейер на ONNX Runtime.

Замер 03.12.2026 (см. `docs/OCR_MODELS_EVALUATION.md`): почти дотягивает до
Apple Vision по точности на русском (CER 0.136 против 0.104) при 0.6 с/страницу
и 76 МБ весов, работает на любой ОС. Поэтому стоит вторым в «Авто» и заменяет
PaddleOCR как основной запасной движок.

Код Apache-2.0; веса — modified OpenRAIL-M: бесплатно для исследований,
личного использования и организаций с выручкой/финансированием до $20M,
запрещено использование в конкурирующем с API Datalab сервисе. PDF2Text —
некоммерческий локальный продукт, условия соблюдены.

Модели (~76 МБ) скачиваются с Hugging Face при первом распознавании и кэшируются.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Callable

from backend.engines.base import OCRPageOutput


class IndraOCREngine:
    name = "indra"

    def __init__(self) -> None:
        self._converter: Any = None

    def available(self) -> bool:
        return importlib.util.find_spec("indra_ocr") is not None

    def _load(self) -> Any:
        if self._converter is None:
            import indra_ocr

            self._converter = indra_ocr.load(threads=4)
        return self._converter

    def recognize_images(
        self,
        images: list[tuple[int, Path]],
        language: str,
        on_page: Callable[[int, int, int], None] | None = None,
    ) -> list[OCRPageOutput]:
        if not self.available():
            raise RuntimeError("Indra не установлена. Выполните: pip install '.[indra]'")
        converter = self._load()
        outputs: list[OCRPageOutput] = []
        total = len(images)
        for index, (page, image) in enumerate(images, start=1):
            if on_page is not None:
                on_page(index, total, page)
            pages = [result for _, result in converter.convert(str(image))]
            text = "\n".join(result.text for result in pages)
            scores = [line.conf for result in pages for line in result.lines]
            outputs.append(
                OCRPageOutput(
                    page=page,
                    text=text,
                    confidence=round(sum(scores) / len(scores), 4) if scores else None,
                )
            )
        return outputs
