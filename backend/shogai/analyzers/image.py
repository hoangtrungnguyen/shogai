"""Image analysis (photos, screenshots, scanned documents).

Uses the local model with its vision projector when SHOGAI_PROVIDER_IMAGE=local (or SHOGAI_PROVIDER=local),
else an OpenAI-compatible vision model (SHOGAI_MODEL_VISION) when SHOGAI_VISION_API_KEY is set, otherwise
Gemini vision (SHOGAI_MODEL_ANALYZE). When and where the photo was taken, and on
which device, come from the file's metadata (shogai.photo_meta); HEIC photos are converted to PNG
before they are sent (shogai.heic).
"""

from __future__ import annotations

import asyncio

from .. import heic, local_llm, vision
from ..config import Settings
from ..gemini import GeminiError, GeminiService
from ..photo_meta import read_photo_details
from ..prompts import ANALYZER_SYSTEM, IMAGE_TASK
from ..schemas import ImageAnalysis
from .base import AnalysisResult, Item, StatusFn, SubjectContext, render_source_markdown


async def analyze_image(
    gem: GeminiService, settings: Settings, ctx: SubjectContext, item: Item, status: StatusFn
) -> AnalysisResult:
    if item.path is None or not item.mime_type:
        raise GeminiError("Image item has no file.")
    details = await asyncio.to_thread(read_photo_details, item.path)
    prompt = ctx.render() + "\n" + IMAGE_TASK.format(
        filename=item.original or item.label, note=item.note or "(none)"
    ) + details.prompt()
    system = ANALYZER_SYSTEM.format(language=settings.language)

    portrait_ok = True
    async with heic.model_image(item.path, item.mime_type, settings, status) as (path, mime_type):
        if settings.uses_local("image"):
            model = settings.local_model
            await status("Looking at the image (local model)…")
            analysis = local_fixes(await local_llm.structured(
                settings,
                image_url=await vision.image_data_url(path, mime_type),
                prompt=prompt,
                system=system,
                schema=ImageAnalysis,
                task="image",
            ))
            # It calls nearly every photo a portrait (a bowl of ramen, a dessert table): never a profile picture.
            portrait_ok = False
        elif settings.vision_api_key:
            model = settings.model_vision
            await status("Looking at the image…")
            analysis = await vision.analyze_structured(
                settings,
                image_url=await vision.image_data_url(path, mime_type),
                prompt=prompt,
                system=system,
                schema=ImageAnalysis,
            )
        else:
            model = settings.model_analyze
            part, uploaded = await gem.file_part(path, mime_type, status)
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
        markdown=render_source_markdown(item, analysis, ctx.name, details=details.markdown()),
        model=model,
        extra_meta={"image_type": analysis.image_type, **details.meta()},
        is_portrait=bool(portrait_ok and analysis.is_portrait and analysis.about_subject),
    )


def local_fixes(analysis: ImageAnalysis) -> ImageAnalysis:
    """Two habits of the local model on real photos (TSK-002.8), fixed before the note is written.

    - It answered "not about the subject" for 4 of 10 photos that were, the user's note saying so, and described them
      anyway; the prompt asks for no observations then. The flag stays only when nothing was found: a wrong one puts a
      warning on the source note, and the advisor skips such notes.
    - It fills an empty visible text with a word like "NONE", which would become a Visible text section.
    """
    update: dict = {}
    if not analysis.about_subject and analysis.observations:
        update["about_subject"] = True
    if analysis.visible_text is not None and analysis.visible_text.strip().strip(".").lower() in _NO_TEXT:
        update["visible_text"] = None
    return analysis.model_copy(update=update) if update else analysis


_NO_TEXT = {"", "none", "n/a", "na", "null", "nothing", "no text", "-", "không có"}
