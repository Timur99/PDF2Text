"""Проверка качества моделей из docs/OCR_MODELS_EVALUATION.md на общем наборе страниц.

Каждый движок запускается отдельным процессом (память M3 Pro/18GB не терпит
torch + paddle + onnx одновременно):

    .venv/bin/python eval_ocr_models.py run vision
    .venv/bin/python eval_ocr_models.py run paddle
    .venv/bin/python eval_ocr_models.py run indra
    .venv/bin/python eval_ocr_models.py run minicpm
    .venv/bin/python eval_ocr_models.py run xiaomi
    .venv/bin/python eval_ocr_models.py run unlimited
    .venv/bin/python eval_ocr_models.py score

Сырые выводы — в benchmark_outputs/ocr_models_eval/outputs/<движок>/<страница>.txt,
сводка — results.json. Эталоны — truth/*.txt (текстовые слои цифровых PDF,
ручная расшифровка сканов/слайдов/конспектов, сгенерированная русская страница).
Метрики: CER (нормализация NFC + схлопывание пробелов) и F1 по мультимножеству
слов (не зависит от порядка обхода страницы).
"""

from __future__ import annotations

import argparse
import base64
import json
import resource
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EVAL = ROOT / "benchmark_outputs" / "ocr_models_eval"
PAGES_DIR = EVAL / "pages"
TRUTH_DIR = EVAL / "truth"
OUT_DIR = EVAL / "outputs"
RESULTS = EVAL / "results.json"

PAGES = [
    "booking_p1", "booking_p2", "zayavlenie_p1", "urok_p3",
    "agents_p3", "dls_p1", "readme_p1", "gen_ru_1",
    "scan_1", "scan_4", "photo_51163323", "test_photo",
]

MINICPM_LLM = next(
    Path.home().glob(
        ".cache/huggingface/hub/models--openbmb--MiniCPM-OCR-1.0-gguf/"
        "snapshots/*/MiniCPM-OCR-1_0-Q4_K_M.gguf"
    )
)
MINICPM_MMPROJ = next(
    Path.home().glob(
        ".cache/huggingface/hub/models--AtomicChat--MiniCPM-OCR-1.0-GGUF/"
        "snapshots/*/mmproj-MiniCPM-OCR-1.0-Q8_0.gguf"
    )
)
MINICPM_PROMPT = "Text Recognition:"
MINICPM_PORT = 8123
# Системный llama.cpp (build 3384) не знает архитектуру qwen35 — используем
# свежую сборку из исходников, если она есть.
LLAMA_SERVER = "/tmp/llamacpp/build/bin/llama-server"
if not Path(LLAMA_SERVER).exists():
    LLAMA_SERVER = "llama-server"

XIAOMI_PROMPT = (
    "Extract all information from the main body of the document image and represent it "
    "in markdown format, ignoring headers and footers. Tables should be expressed in OTSL "
    "format, formulas in the document should be represented using LATEX format, and the "
    "parsing should be organized according to the reading order."
)


def norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def cer(reference: str, hypothesis: str) -> float:
    ref, hyp = norm(reference), norm(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    previous = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        current = [i]
        for j, h in enumerate(hyp, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1] / len(ref)


def word_f1(reference: str, hypothesis: str) -> float:
    ref = Counter(norm(reference).lower().split())
    hyp = Counter(norm(hypothesis).lower().split())
    if not ref or not hyp:
        return 0.0
    common = sum((ref & hyp).values())
    if not common:
        return 0.0
    precision = common / sum(hyp.values())
    recall = common / sum(ref.values())
    return 2 * precision * recall / (precision + recall)


def rss_gb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**3, 2)


def page_path(stem: str) -> Path:
    for suffix in (".png", ".jpg"):
        candidate = PAGES_DIR / f"{stem}{suffix}"
        if candidate.exists():
            return candidate
    raise FileNotFoundError(stem)


def load_results() -> dict:
    if RESULTS.exists():
        return json.loads(RESULTS.read_text(encoding="utf-8"))
    return {}


def save_results(data: dict) -> None:
    RESULTS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def record(engine: str, page: str, seconds: float, text: str, error: str | None = None, extra: dict | None = None) -> None:
    results = load_results()
    entry = {"seconds": round(seconds, 2), "chars": len(text)}
    if error:
        entry["error"] = error
    if extra:
        entry.update(extra)
    results.setdefault(engine, {})[page] = entry
    save_results(results)
    out = OUT_DIR / engine
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{page}.txt").write_text(text, encoding="utf-8")
    status = f"ERROR {error}" if error else f"{len(text)} chars"
    print(f"[{engine}] {page}: {status} in {seconds:.1f}s", flush=True)


def run_pages(engine: str, fn) -> None:
    started = time.perf_counter()
    for stem in PAGES:
        page_started = time.perf_counter()
        try:
            text = fn(page_path(stem))
            record(engine, stem, time.perf_counter() - page_started, text)
        except Exception as exc:  # noqa: BLE001 — протоколируем и идём дальше
            record(engine, stem, time.perf_counter() - page_started, "", f"{type(exc).__name__}: {exc}")
    results = load_results()
    results.setdefault(engine, {})["_meta"] = {
        "load_plus_total_seconds": round(time.perf_counter() - started, 2),
        "peak_rss_gb": rss_gb(),
    }
    save_results(results)


# ---------- Движки ----------

def run_vision() -> None:
    from backend.engines import AppleVisionEngine

    engine = AppleVisionEngine()
    run_pages("apple_vision", lambda p: engine.recognize_images([(1, p)], "ru")[0].text)


def run_paddle() -> None:
    from backend.engines import PaddleOCREngine

    engine = PaddleOCREngine()
    run_pages("paddleocr", lambda p: engine.recognize_images([(1, p)], "ru")[0].text)


def run_indra() -> None:
    import indra_ocr

    conv = indra_ocr.load(threads=4)

    def recognize(path: Path) -> str:
        pages = [page for _, page in conv.convert(str(path))]
        return "\n".join(page.text for page in pages)

    run_pages("indra", recognize)


def run_ocria() -> None:
    # OCRia-nano-1 (LlamaIndex) — detector+router+recognizers+LayoutNet на ONNX Runtime.
    from liteparse import LiteParse

    parser = LiteParse(ocr_backend="ocria-nano", output_format="text")

    def recognize(path: Path) -> str:
        return parser.parse(str(path)).text

    run_pages("ocria_nano", recognize)


def run_minicpm() -> None:
    import urllib.request

    import requests

    server = subprocess.Popen(
        [
            LLAMA_SERVER, "-m", str(MINICPM_LLM), "--mmproj", str(MINICPM_MMPROJ),
            "--port", str(MINICPM_PORT), "--ctx-size", "8192", "--temp", "0",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(120):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{MINICPM_PORT}/v1/models", timeout=2)
                break
            except Exception:
                time.sleep(2)
        else:
            raise RuntimeError("llama-server не поднялся за 4 минуты")

        def recognize(path: Path) -> str:
            data = base64.b64encode(path.read_bytes()).decode()
            mime = "image/png" if path.suffix == ".png" else "image/jpeg"
            resp = requests.post(
                f"http://127.0.0.1:{MINICPM_PORT}/v1/chat/completions",
                json={
                    "model": "minicpm-ocr",
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": MINICPM_PROMPT},
                            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}},
                        ],
                    }],
                    "temperature": 0,
                },
                timeout=600,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]

        run_pages("minicpm_gguf", recognize)
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


def run_xiaomi() -> None:
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    dtype = torch.float16 if device != "cpu" else torch.float32
    processor = AutoProcessor.from_pretrained("xiaomi-research/Xiaomi-OCR-0")
    model = (
        AutoModelForImageTextToText.from_pretrained("xiaomi-research/Xiaomi-OCR-0", dtype=dtype)
        .to(device)
        .eval()
    )

    def recognize(path: Path) -> str:
        messages = [{
            "role": "user",
            "content": [
                {"type": "image", "url": str(path)},
                {"type": "text", "text": XIAOMI_PROMPT},
            ],
        }]
        inputs = processor.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True,
            return_dict=True, return_tensors="pt",
        ).to(device)
        with torch.inference_mode():
            output = model.generate(**inputs, max_new_tokens=4096, do_sample=False)
        new_tokens = output[:, inputs["input_ids"].shape[1]:]
        return processor.batch_decode(new_tokens, skip_special_tokens=True)[0]

    run_pages("xiaomi_ocr0", recognize)


def run_unlimited() -> None:
    import transformers.dynamic_module_utils as dmu

    # Remote-код baidu объявляет import triton (CUDA-ядра). На macOS triton не
    # ставится, а на MPS эти пути не выполняются — пропускаем triton в проверке
    # импортов, остальное проверяем как раньше.
    _orig_check_imports = dmu.check_imports

    def _check_imports_no_triton(filename):
        import importlib
        import os

        imports = dmu.get_imports(filename)
        missing = []
        for imp in imports:
            if imp == "triton":
                continue
            try:
                importlib.import_module(imp)
            except ImportError as exception:
                if "No module named" in str(exception):
                    missing.append(imp)
                else:
                    raise
        if missing:
            raise ImportError(
                "This modeling file requires the following packages that were not found "
                f"in your environment: {', '.join(missing)}."
            )
        return dmu.get_relative_imports(filename)

    dmu.check_imports = _check_imports_no_triton

    import torch
    from transformers import AutoModel, AutoTokenizer

    # Remote-код в двух местах зовёт .cuda() (masked_scatter_). На Mac без CUDA
    # делаем .cuda() no-op: веса уже на MPS, тензоры тоже переносим туда заранее.
    torch.Tensor.cuda = lambda self, *a, **k: self  # type: ignore[assignment]

    tokenizer = AutoTokenizer.from_pretrained("baidu/Unlimited-OCR-2", trust_remote_code=True)
    model = (
        AutoModel.from_pretrained(
            "baidu/Unlimited-OCR-2", trust_remote_code=True,
            use_safetensors=True, torch_dtype=torch.bfloat16,
        )
        .eval()
        .to("mps")
    )

    def recognize(path: Path) -> str:
        res = model.infer(
            tokenizer,
            image_file=str(path),
            save_results=False,
            max_length=32768,
            no_repeat_ngram_size=35,
            ngram_window=128,
        )
        # Возвращает строку либо кортеж (текст, число токенов, ...) —
        # в разных ревизиях remote-кода по-разному.
        if isinstance(res, str):
            return res
        if isinstance(res, dict):
            return str(res.get("text", ""))
        return str(res[0])

    run_pages("unlimited_ocr2", recognize)


# ---------- Сводка ----------

def clean_output(engine: str, text: str) -> str:
    """Приводим вывод движка к чистому тексту перед метриками.

    Unlimited-OCR 2 пишет layout-разметку (<PAGE><BLOCK>type[x0,y0,x1,y1]<FORK>текст) —
    без чистки её теги считались бы ошибками против текстового эталона.
    """
    if engine != "unlimited_ocr2":
        return text
    lines = []
    for line in text.splitlines():
        if "<FORK>" in line:
            line = line.split("<FORK>", 1)[1]
        lines.append(line)
    return "\n".join(lines)


def score() -> None:
    results = load_results()
    print(f"{'движок':<16} {'CER':>6} {'F1':>6} {'сек/стр':>8} {'страниц'}")
    print("-" * 52)
    summary = {}
    for engine, pages in results.items():
        cers, f1s, times, n = [], [], [], 0
        for stem in PAGES:
            entry = pages.get(stem)
            if not entry or entry.get("error"):
                continue
            truth_file = TRUTH_DIR / f"{stem}.txt"
            if not truth_file.exists():
                continue
            truth = truth_file.read_text(encoding="utf-8")
            out_file = OUT_DIR / engine / f"{stem}.txt"
            if not out_file.exists():
                continue
            hypothesis = clean_output(engine, out_file.read_text(encoding="utf-8"))
            cers.append(cer(truth, hypothesis))
            f1s.append(word_f1(truth, hypothesis))
            times.append(entry["seconds"])
            n += 1
        if n:
            summary[engine] = {
                "pages": n,
                "cer_mean": round(sum(cers) / n, 4),
                "word_f1_mean": round(sum(f1s) / n, 4),
                "sec_per_page_mean": round(sum(times) / n, 2),
            }
            print(
                f"{engine:<16} {summary[engine]['cer_mean']:>6.3f} "
                f"{summary[engine]['word_f1_mean']:>6.3f} "
                f"{summary[engine]['sec_per_page_mean']:>8.2f} {n}"
            )
    (EVAL / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("engine", choices=["vision", "paddle", "indra", "ocria", "minicpm", "xiaomi", "unlimited"])
    sub.add_parser("score")
    args = parser.parse_args()
    if args.cmd == "score":
        score()
        return
    {
        "vision": run_vision,
        "paddle": run_paddle,
        "indra": run_indra,
        "ocria": run_ocria,
        "minicpm": run_minicpm,
        "xiaomi": run_xiaomi,
        "unlimited": run_unlimited,
    }[args.engine]()


if __name__ == "__main__":
    sys.exit(main())
