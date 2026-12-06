from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile

from backend.app.context import MAX_UPLOAD_BYTES, pipeline, store
from backend.domain.models import EngineChoice, JobRecord, JobStatus

router = APIRouter(prefix="/api/v1")

ALLOWED_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")


def _public_job(job: JobRecord) -> dict:
    payload = job.model_dump(mode="json", exclude={"result"})
    if job.result is not None:
        payload["path"] = job.result.path.value
        payload["engine_used"] = job.result.engine
        payload["page_count"] = job.result.metadata.get("page_count")
        payload["ocr_pages"] = job.result.metadata.get("ocr_pages", [])
        payload["pdf_type"] = job.result.triage.pdf_type if job.result.triage else None
    return payload


def _run_job(job_id: str, path: Path) -> None:
    job = store.get(job_id)
    if job is None:
        return
    try:
        result = pipeline.run(job, path)
        job.result = result
        job.touch(JobStatus.completed, 100, "Готово")
        store.save(job)
    except Exception as exc:
        job.error = str(exc)
        job.touch(JobStatus.failed, job.progress, "Ошибка")
        store.save(job)


def _engine_available(name: str) -> bool:
    engine = pipeline.engine_by_name(name)
    return engine is not None and engine.available()


@router.get("/engines")
def engines() -> dict:
    # Второй распознаватель — один сегмент, как требует DESIGN.md: если стоит
    # Indra, она и показывается; иначе PaddleOCR. Оба одновременно не нужны.
    fallback = "indra" if _engine_available("indra") else "paddleocr"
    fallback_description = (
        "Второй распознаватель — на случай, если первый ошибся на конкретном "
        "файле. Быстрый, на CPU, ставится отдельно (pip install '.[indra]')"
        if fallback == "indra"
        else "Второй распознаватель — на случай, если первый ошибся на "
        "конкретном файле. Заметно медленнее, ставится отдельно"
    )
    return {
        "default": EngineChoice.auto.value,
        "engines": [
            # Названия — по тому, что произойдёт с документом, а не по имени движка:
            # «Apple Vision» и «PaddleOCR» ничего не говорят человеку с фоткой договора.
            # По типу файла назвать нельзя: скан PDF и фотография требуют одного режима,
            # а «Для PDF» на сканированном PDF отказал бы — название обмануло бы выбор.
            {
                "id": "auto",
                "label": "Авто",
                "available": True,
                "description": "Подходит для всего. Готовый текст берётся как есть, "
                "распознавание запускается только на страницах, где текста нет",
            },
            {
                "id": "native",
                "label": "Готовый текст",
                "available": True,
                "description": "Только текст, который уже лежит внутри PDF. Мгновенно и без "
                "ошибок распознавания. На сканах и фотографиях откажет",
            },
            {
                "id": "vision",
                "label": "Распознать",
                "available": _engine_available("vision"),
                "description": "Для сканов, фотографий и снимков экрана. Распознаёт каждую "
                "страницу, даже если текст на ней уже есть",
            },
            {
                "id": fallback,
                "label": "Другой движок",
                "available": _engine_available(fallback),
                "description": fallback_description,
            },
        ],
    }


@router.post("/jobs")
async def create_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    engine: EngineChoice = Form(EngineChoice.auto),
    language: str = Form("ru"),
) -> dict:
    data = await file.read()
    if not data:
        raise HTTPException(400, "Пустой файл")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Файл больше лимита {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    filename = file.filename or "upload"
    if not filename.lower().endswith(ALLOWED_SUFFIXES):
        raise HTTPException(415, "Поддерживаются PDF и изображения")

    job, path = store.create(filename, data, engine=engine, language=language)
    job.touch(JobStatus.queued, 1, "Файл принят, обработка в фоне")
    store.save(job)
    background_tasks.add_task(_run_job, job.id, path)
    return _public_job(job)


@router.get("/jobs")
def list_jobs() -> dict:
    return {"jobs": [_public_job(job) for job in store.list()]}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "Задача не найдена")
    return _public_job(job)


@router.get("/jobs/{job_id}/result")
def get_result(job_id: str) -> dict:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "Задача не найдена")
    if job.status == JobStatus.failed:
        raise HTTPException(422, job.error or "Ошибка обработки")
    if job.result is None:
        raise HTTPException(409, "Результат ещё не готов")
    return job.result.model_dump(mode="json")


@router.delete("/jobs/{job_id}")
def delete_job(job_id: str) -> dict:
    if not store.delete(job_id):
        raise HTTPException(404, "Задача не найдена")
    return {"deleted": job_id}
