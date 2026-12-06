"""Image analysis (photos, screenshots, scanned documents).

Uses an OpenAI-compatible vision model (SHOGAI_MODEL_VISION) when SHOGAI_VISION_API_KEY
is set, otherwise Gemini vision (SHOGAI_MODEL_ANALYZE).
"""

from __future__ import annotations

from .. import vision
from ..config import Settings
from ..gemini import GeminiError, GeminiService
from ..prompts import ANALYZER_SYSTEM, IMAGE_TASK
from ..schemas import ImageAnalysis
from .base import AnalysisResult, Item, StatusFn, SubjectContext, render_source_markdown


async def analyze_image(
    gem: GeminiService, settings: Settings, ctx: SubjectContext, item: Item, status: StatusFn
) -> AnalysisResult:
    if item.path is None or not item.mime_type:
        raise GeminiError("Image item has no file.")
    prompt = ctx.render() + "\n" + IMAGE_TASK.format(
        filename=item.original or item.label, note=item.note or "(none)"
    )
    system = ANALYZER_SYSTEM.format(language=settings.language)

    if settings.vision_api_key:
        model = settings.model_vision
        await status("Looking at the image…")
        analysis = await vision.analyze_structured(
            settings,
            image_url=await vision.image_data_url(item.path, item.mime_type),
            prompt=prompt,
            system=system,
            schema=ImageAnalysis,
        )
    else:
        model = settings.model_analyze
        part, uploaded = await gem.file_part(item.path, item.mime_type, status)
        try:
            await status("Looking at the image…")
            analysis, _ = await gem.generate_structured(
                model=model,
                contents=[part, prompt],
                schema=ImageAnalysis,
                system=system,
                task="image",
                thinking=settings.analyze_thinking,
            )
        finally:
            await gem.delete_file(uploaded)

    return AnalysisResult(
        item=item,
        analysis=analysis,
        markdown=render_source_markdown(item, analysis, ctx.name),
        model=model,
        extra_meta={"image_type": analysis.image_type},
        is_portrait=bool(analysis.is_portrait and analysis.about_subject),
    )
