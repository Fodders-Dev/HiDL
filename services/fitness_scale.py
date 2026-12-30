"""Парсинг умных весов (текст/фото/тайлинг длинных отчётов) и тренды тела HiDL."""

from __future__ import annotations

import base64
import html as _html_mod
import io
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.fitness_nutrition as _mod
    return _mod


_SCALE_WEIGHT_RE = re.compile(
    r"(?:вес(?:\s+(?:сейчас|сегодня|стал))?|weight|взвесил(?:ся|ась|ись)?|на\s+весах)\s*[:=-]?\s*(\d{2,3}(?:\.\d+)?)"
)
_SCALE_HEAD_WEIGHT_RE = re.compile(r"^\s*(\d{2,3}(?:\.\d+)?)\b")
_SCALE_FAT_RE = re.compile(r"(?:жир[а-я]*|fat)\s*[:=-]?\s*(\d+(?:\.\d+)?)")
_SCALE_MUSCLE_RE = re.compile(r"(?:мышц[а-я]*|muscle)\s*[:=-]?\s*(\d+(?:\.\d+)?)")
_SCALE_WATER_RE = re.compile(r"(?:вод[а-я]*|water)\s*[:=-]?\s*(\d+(?:\.\d+)?)")
_SCALE_VISCERAL_RE = re.compile(r"(?:висц[а-я]*|visceral)\s*[:=-]?\s*(\d+(?:\.\d+)?)")
_SCALE_BMI_RE = re.compile(r"(?:имт|bmi)\s*[:=-]?\s*(\d+(?:\.\d+)?)")

_SCALE_PARSE_PROMPT = (
    "Ты — парсер умных весов HiDL (Xiaomi Mi Fitness, Zepp Life, Mi Fit, Picooc, Huawei Health, Apple Health). "
    "Изображение может быть на русском ИЛИ английском языке, может быть длинным вертикальным отчётом, "
    "нарезанным на несколько пересекающихся фрагментов (тогда объедини показатели со всех фрагментов), "
    "или второй половиной экрана отчёта без цифры веса. "
    "Верни строго JSON:\n"
    "{\"is_scale_screen\": bool, \"weight\": float|null, \"body_fat_pct\": float|null, "
    "\"muscle_mass_kg\": float|null, \"water_pct\": float|null, \"visceral_fat\": float|null, \"bmi\": float|null}.\n"
    "Правила:\n"
    "- is_scale_screen: true ТОЛЬКО если на фото экран/отчёт приложения умных весов или дисплей весов; "
    "false для еды, чеков, этикеток, мемов и обычных фото.\n"
    "- weight: текущий вес в кг (НЕ бери 'Стандартный вес'/'Контроль веса'/'Standard weight'/'Fat-free body weight'). "
    "Если веса нет на экране, верни null.\n"
    "- body_fat_pct: процент жира (%, 'Body fat percentage'/'Процент жировой массы тела'; НЕ путай с 'Fat mass' в кг и висцеральным жиром).\n"
    "- muscle_mass_kg: мышцы строго в кг (предпочитай 'Muscle mass'/'Мышечная масса' в кг; если есть только 'Skeletal muscle mass'/'Масса скелетных мышц' в кг — бери её; "
    "если есть только %, и виден weight — посчитай weight*pct/100; НЕ бери 'Fat-free body weight'/'Безжировая масса' и 'Protein mass').\n"
    "- water_pct: % воды в организме ('Body water'/'Вода в организме' %; если указана только 'Body water mass' в кг и виден weight — посчитай water_kg/weight*100).\n"
    "- visceral_fat: висцеральный жир ('Visceral fat rating'/'Уровень висцерального жира').\n"
    "- bmi: ИМТ / BMI."
)


def _inspect_and_tile_scale_image(
    image_bytes: bytes,
    image_mime: str = "image/jpeg",
) -> Tuple[List[str], Dict[str, Any]]:
    """Нарезать длинные вертикальные отчёты (например, Xiaomi 'Поделиться') с перекрытием и сохранить детали."""
    b64_orig = base64.b64encode(image_bytes).decode("ascii")
    fallback_urls = [f"data:{image_mime};base64,{b64_orig}"]
    fallback_meta: Dict[str, Any] = {
        "tiled": False,
        "tile_count": 1,
        "width": 0,
        "height": 0,
        "is_tall": False,
        "is_low_res_tall": False,
    }
    try:
        from PIL import Image
    except Exception:
        return fallback_urls, fallback_meta

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            if w <= 0 or h <= 0:
                return fallback_urls, fallback_meta
            aspect = h / float(w)
            is_tall = aspect >= 2.1
            is_low_res_tall = bool(is_tall and w < 350)
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)

            if is_tall:
                rgb = img.convert("RGB")
                n_tiles = min(4, max(2, int(round(aspect / 1.5))))
                base_step = h / float(n_tiles)
                overlap = int(round(base_step * 0.14))
                urls: List[str] = []
                for idx in range(n_tiles):
                    y0 = max(0, int(round(idx * base_step)) - (overlap if idx > 0 else 0))
                    y1 = min(h, int(round((idx + 1) * base_step)) + (overlap if idx < n_tiles - 1 else 0))
                    if y1 <= y0:
                        continue
                    crop = rgb.crop((0, y0, w, y1))
                    tw, th = crop.size
                    if w < 320:
                        crop = crop.resize((tw * 2, th * 2), resample=resample)
                    elif max(tw, th) > 1600:
                        scale = 1600.0 / float(max(tw, th))
                        crop = crop.resize(
                            (max(1, int(round(tw * scale))), max(1, int(round(th * scale)))),
                            resample=resample,
                        )
                    out_buf = io.BytesIO()
                    if crop.width < 450:
                        crop.save(out_buf, format="PNG", optimize=True)
                        tile_mime = "image/png"
                    else:
                        crop.save(out_buf, format="JPEG", quality=92)
                        tile_mime = "image/jpeg"
                    urls.append(
                        f"data:{tile_mime};base64,{base64.b64encode(out_buf.getvalue()).decode('ascii')}"
                    )
                if urls:
                    return urls, {
                        "tiled": len(urls) > 1,
                        "tile_count": len(urls),
                        "width": w,
                        "height": h,
                        "is_tall": True,
                        "is_low_res_tall": is_low_res_tall,
                    }

            if max(w, h) > 2000:
                rgb = img.convert("RGB")
                scale = 2000.0 / float(max(w, h))
                resized = rgb.resize(
                    (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                    resample=resample,
                )
                out_buf = io.BytesIO()
                resized.save(out_buf, format="JPEG", quality=92)
                return [
                    f"data:image/jpeg;base64,{base64.b64encode(out_buf.getvalue()).decode('ascii')}"
                ], {
                    "tiled": False,
                    "tile_count": 1,
                    "width": w,
                    "height": h,
                    "is_tall": False,
                    "is_low_res_tall": False,
                }

            return fallback_urls, {
                "tiled": False,
                "tile_count": 1,
                "width": w,
                "height": h,
                "is_tall": False,
                "is_low_res_tall": False,
            }
    except Exception:
        return fallback_urls, fallback_meta


def is_tall_scale_like_image(image_bytes: bytes) -> bool:
    """Вернуть True, если картинка похожа на длинный вертикальный экспорт приложения весов."""
    if not image_bytes:
        return False
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            return w > 0 and (h / float(w)) >= 2.1
    except Exception:
        return False


def _validate_scale_payload(
    raw: Dict[str, Any],
    *,
    allow_partial: bool = False,
) -> Optional[Dict[str, Any]]:
    def _num(key: str, lo: float, hi: float) -> Optional[float]:
        val = raw.get(key)
        if val is None or val == "":
            return None
        try:
            f = float(str(val).replace(",", "."))
        except (TypeError, ValueError):
            return None
        if lo <= f <= hi:
            return round(f, 2)
        return None

    weight = _num("weight", 25.0, 300.0)
    fat = _num("body_fat_pct", 3.0, 70.0)
    muscle = _num("muscle_mass_kg", 10.0, 120.0)
    water = _num("water_pct", 25.0, 80.0)
    visc = _num("visceral_fat", 1.0, 50.0)
    bmi = _num("bmi", 10.0, 70.0)
    if weight is None:
        if not allow_partial:
            return None
        if all(v is None for v in (fat, muscle, water, visc, bmi)):
            return None
    return {
        "weight": round(weight, 1) if weight is not None else None,
        "body_fat_pct": fat,
        "muscle_mass_kg": muscle,
        "water_pct": water,
        "visceral_fat": visc,
        "bmi": bmi,
    }


def _parse_scale_offline(raw_text: str) -> Optional[Dict[str, Any]]:
    text = str(raw_text or "").strip().replace(",", ".")
    if not text:
        return None
    low = text.casefold().replace("ё", "е")

    def _find(pattern_re: re.Pattern[str]) -> Optional[float]:
        m = pattern_re.search(low)
        if not m:
            return None
        try:
            return float(m.group(1))
        except Exception:
            return None

    w = _find(_SCALE_WEIGHT_RE)
    if w is None:
        m0 = _SCALE_HEAD_WEIGHT_RE.match(low)
        if m0:
            w = float(m0.group(1))

    payload = {
        "weight": w,
        "body_fat_pct": _find(_SCALE_FAT_RE),
        "muscle_mass_kg": _find(_SCALE_MUSCLE_RE),
        "water_pct": _find(_SCALE_WATER_RE),
        "visceral_fat": _find(_SCALE_VISCERAL_RE),
        "bmi": _find(_SCALE_BMI_RE),
    }
    return _validate_scale_payload(payload)


async def parse_smart_scale_input(
    *,
    raw_text: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    llm_client_instance: Optional[LLMClient] = None,
    require_scale_screen: bool = False,
    allow_partial: bool = False,
) -> Dict[str, Any]:
    """Распознать данные умных весов (вес, % жира, мышцы, вода, висц. жир, ИМТ) по фото/файлу или тексту."""
    client = llm_client_instance or _hub().default_llm_client
    clean_text = str(raw_text or "").strip()

    if image_bytes:
        if not client.is_configured():
            return {"ok": False, "error": "llm_not_configured"}
        data_urls, img_meta = _inspect_and_tile_scale_image(image_bytes, image_mime)
        prompt_parts = ["Извлеки все доступные показатели состава тела с отчёта умных весов."]
        if len(data_urls) > 1:
            prompt_parts.append(
                f"Это {len(data_urls)} перекрывающихся вертикальных фрагмента одного длинного отчёта (сверху вниз). Объедини все поля в один JSON."
            )
        if clean_text:
            prompt_parts.append(f"Подпись пользователя: {clean_text}")
        res = await client.complete_json(
            _SCALE_PARSE_PROMPT,
            " ".join(prompt_parts),
            temperature=0.0,
            max_tokens=500,
            image_data_urls=data_urls,
        )
        if not res.ok or not isinstance(res.data, dict):
            return {"ok": False, "error": res.error or "vision_parse_failed"}
        if require_scale_screen and res.data.get("is_scale_screen") is False:
            return {"ok": False, "error": "not_scale_screen"}
        valid = _validate_scale_payload(res.data, allow_partial=allow_partial)
        if not valid:
            return {"ok": False, "error": "no_scale_metrics"}
        extra_count = sum(
            1
            for k in ("body_fat_pct", "muscle_mass_kg", "water_pct", "visceral_fat", "bmi")
            if valid.get(k) is not None
        )
        low_res_warning = bool(img_meta.get("is_low_res_tall") and extra_count < 2)
        return {
            "ok": True,
            "used_llm": True,
            "source": "scale_photo",
            "partial": valid["weight"] is None,
            "tiled": bool(img_meta.get("tiled")),
            "tile_count": int(img_meta.get("tile_count") or 1),
            "low_res_warning": low_res_warning,
            **valid,
        }

    if not clean_text:
        return {"ok": False, "error": "empty_input"}

    offline = _parse_scale_offline(clean_text)
    if offline:
        has_extra = any(offline.get(k) is not None for k in ("body_fat_pct", "muscle_mass_kg", "water_pct", "visceral_fat", "bmi"))
        return {
            "ok": True,
            "used_llm": False,
            "source": "scale_text" if has_extra else "manual",
            "partial": False,
            "tiled": False,
            "tile_count": 1,
            "low_res_warning": False,
            **offline,
        }

    if client.is_configured():
        res = await client.complete_json(
            _SCALE_PARSE_PROMPT,
            f"Извлеки замеры весов из текста:\n{clean_text}",
            temperature=0.0,
            max_tokens=450,
        )
        if res.ok and isinstance(res.data, dict):
            valid = _validate_scale_payload(res.data, allow_partial=allow_partial)
            if valid:
                return {
                    "ok": True,
                    "used_llm": True,
                    "source": "scale_text",
                    "partial": valid["weight"] is None,
                    "tiled": False,
                    "tile_count": 1,
                    "low_res_warning": False,
                    **valid,
                }

    return {"ok": False, "error": "no_scale_metrics"}


def format_body_trend_feedback(trend: Dict[str, Any], goal: str = "loss") -> str:
    """Поддерживающий комментарий по тренду веса, воды, висц. жира и рекомпозиции."""
    w_d = trend.get("weight_delta")
    f_d = trend.get("fat_delta")
    m_d = trend.get("muscle_delta")
    water_d = trend.get("water_delta")
    visc_d = trend.get("visceral_delta")
    latest = trend.get("latest") if isinstance(trend.get("latest"), dict) else {}
    count = int(trend.get("count") or 0)
    visc_note = (
        f" Висцеральный жир уже снизился на {visc_d:g}!"
        if visc_d is not None and float(visc_d) <= -1.0
        else ""
    )

    if count < 2 or w_d is None:
        visc_now = latest.get("visceral_fat")
        if visc_now is not None and float(visc_now) >= 13.0:
            return (
                f"Точка отсчёта задана (висц. жир {float(visc_now):g} — отличный приоритет для снижения: "
                "он уходит быстрее всего на шагах и умеренном дефиците)."
            )
        return "Первые замеры задают точку отсчёта. Сравнивать будем спокойный тренд за 2–4 недели, а не разовые цифры."

    if f_d is not None and f_d <= -0.3 and w_d >= -0.4:
        muscle_note = f", а мышцы +{m_d:.1f} кг" if m_d is not None and m_d >= 0.2 else ""
        return (
            f"🔥 Отличная рекомпозиция: вес почти ровный ({w_d:+.1f} кг), "
            f"но жир уже ушёл на {f_d:.1f}%{muscle_note}! Именно так тело подтягивается.{visc_note}"
        )
    if w_d > 0.1 and ((water_d is not None and float(water_d) >= 0.3) or (f_d is not None and f_d <= 0.1)):
        return (
            f"💧 Плюс {w_d:+.1f} кг — это вода/гликоген или соль, а не жир (жир не вырос). "
            "Не режь калории с паники, просто держи воду и режим сна."
        )
    if goal in {"loss", "recomp"} and w_d <= -0.4:
        return f"📉 За {trend.get('days', 30)} дн. вес плавно снижается ({w_d:+.1f} кг) — здоровый темп без срывов.{visc_note}"
    if goal == "loss" and 0.1 < w_d <= 1.0:
        return "💧 Небольшой плюс за короткий отрезок чаще всего даёт вода, соль или поздний ужин — смотрим на длинный тренд."
    return f"📊 Тренд за {trend.get('days', 30)} дн.: {w_d:+.1f} кг. Держи ровный ритм без жёстких рамок.{visc_note}"


def format_scale_saved_summary(
    row: Dict[str, Any],
    trend: Dict[str, Any],
    targets: Dict[str, Any],
    goal: str = "loss",
    *,
    merged: bool = False,
    low_res_warning: bool = False,
    karma_note: str = "",
    action_plan: Optional[Dict[str, Any]] = None,
) -> str:
    """Собрать полный HTML-ответ после сохранения или дополнения замера весов."""
    bits = [f"вес <b>{float(row['weight']):.1f} кг</b>"]
    if row.get("body_fat_pct") is not None:
        bits.append(f"жир <b>{float(row['body_fat_pct']):.1f}%</b>")
    if row.get("muscle_mass_kg") is not None:
        bits.append(f"мышцы <b>{float(row['muscle_mass_kg']):.1f} кг</b>")
    if row.get("water_pct") is not None:
        bits.append(f"вода {float(row['water_pct']):.1f}%")
    if row.get("visceral_fat") is not None:
        bits.append(f"висц. жир <b>{float(row['visceral_fat']):g}</b>")
    if row.get("bmi") is not None:
        bits.append(f"ИМТ {float(row['bmi']):.1f}")

    head = "✅ <b>Дополнила свежий замер:</b>" if merged else "✅ <b>Записала замер:</b>"
    lines = [f"{head} {', '.join(bits)}."]
    if karma_note:
        lines.append(_html_mod.escape(karma_note))
    lines.append(_html_mod.escape(format_body_trend_feedback(trend, goal)))

    lean_note = ""
    if targets.get("lean_mass_kg") is not None and targets.get("bmr"):
        lean_note = f"\n🧬 Сухая масса: <b>{targets['lean_mass_kg']} кг</b> · базовый обмен ~<b>{targets['bmr']} ккал</b>"

    if not targets.get("mindful_mode"):
        lines.append(
            f"{lean_note}\n🔥 Ориентир КБЖУ: <b>{targets['kcal']} ккал</b> "
            f"(Б {targets['protein_g']}г / Ж {targets['fat_g']}г / У {targets['carbs_g']}г)."
        )

    if isinstance(action_plan, dict) and (action_plan.get("diagnosis") or action_plan.get("action_today")):
        lines.append("")
        lines.append(f"🎯 <b>Тренер HiDL:</b> {_html_mod.escape(str(action_plan.get('diagnosis') or ''))}")
        if action_plan.get("action_today"):
            action_label = str(action_plan.get("action_label") or "Что делать сейчас")
            lines.append(f"👉 <b>{_html_mod.escape(action_label)}:</b> {_html_mod.escape(str(action_plan['action_today']))}")

    if low_res_warning:
        lines.append(
            "\n💡 <i>Telegram сильно сжал длинный отчёт — мелкие цифры снизу могли размыться. "
            "В следующий раз отправь «Поделиться» из Xiaomi <b>как файл (без сжатия)</b> или двумя обычными скринами.</i>"
        )
    elif not merged and any(row.get(k) is None for k in ("muscle_mass_kg", "water_pct", "visceral_fat")):
        lines.append(
            "\n💡 <i>Если мышцы, вода и висцеральный жир на втором экране — просто скинь второй скрин следом, я сама допишу их к этому замеру.</i>"
        )
    return "\n".join(lines).strip()
