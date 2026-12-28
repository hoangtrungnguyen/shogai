"""Text analysis: personal thoughts, notes, chat exports, documents and web pages.

With SHOGAI_PROVIDER_TEXT=local (or SHOGAI_PROVIDER=local) the local model reads typed text, text files and links
(fetched through web_tools); PDFs and other documents still go to Gemini, which can read them.
"""

from __future__ import annotations

from google.genai import types

from .. import local_llm
from ..config import Settings
from ..gemini import GeminiError, GeminiService, web_sources
from ..prompts import ANALYZER_SYSTEM, TEXT_TASK
from ..schemas import SourceAnalysis
from .base import AnalysisResult, Item, StatusFn, SubjectContext, local_fixes, render_source_markdown

MAX_TEXT_CHARS = 1_500_000  # ~400k tokens; leaves room for the prompt
TEXT_FILE_TYPES = ("text/", "application/json")  # files the local model can read as plain text


def local_text_limit(settings: Settings) -> int:
    """Characters of source text that fit the local model's context next to the prompt and the answer."""
    return max(2_000, (settings.local_context - 4_500) * 3)  # ~3 characters a token; prompt + answer take ~4.5k


def _local_reads(item: Item) -> bool:
    if item.text is not None or (item.url and item.path is None):
        return True
    return item.path is not None and (item.mime_type or "").startswith(TEXT_FILE_TYPES)


async def _analyze_local(settings: Settings, ctx: SubjectContext, item: Item, status: StatusFn) -> AnalysisResult:
    web: list[dict[str, str]] = []
    if item.text is not None:
        text = item.text.strip()
    elif item.path is not None:
        text = item.path.read_text(encoding="utf-8", errors="replace").strip()
    else:
        await status("Opening the link…")
        text = await local_llm.read_url(settings, item.url)
        web = [{"title": item.url, "uri": item.url}]
    if not text:
        raise GeminiError("The text is empty.")
    limit = local_text_limit(settings)
    truncated = ""
    if len(text) > limit:
        text = text[:limit]
        truncated = "\n(Note: the source was truncated to fit the local model.)"
    await status("Reading (local model)…")
    analysis = local_fixes(await local_llm.structured(
        settings,
        prompt=ctx.render(local=True) + "\n" + TEXT_TASK.format(
            label=item.label, note=item.note or "(none)", content=f"<source>\n{text}\n</source>{truncated}"),
        schema=SourceAnalysis,
        system=ANALYZER_SYSTEM.format(language=settings.language),
        task="text",
    ), f"{item.label}\n{item.note or ''}\n{text}")
    return AnalysisResult(
        item=item,
        analysis=analysis,
        markdown=render_source_markdown(item, analysis, ctx.name, web=web),
        model=settings.local_model,
        web_sources=web,
    )


async def analyze_text(
    gem: GeminiService, settings: Settings, ctx: SubjectContext, item: Item, status: StatusFn
) -> AnalysisResult:
    if settings.uses_local("text") and _local_reads(item):
        return await _analyze_local(settings, ctx, item, status)
    contents: list = []
    tools: list[types.Tool] | None = None
    uploaded = None

    if item.text is not None:
        text = item.text.strip()
        if not text:
            raise GeminiError("The text is empty.")
        truncated = ""
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS]
            truncated = "\n(Note: the source was truncated because it is very long.)"
        content = f"<source>\n{text}\n</source>{truncated}"
    elif item.path is not None and item.mime_type:
        part, uploaded = await gem.file_part(item.path, item.mime_type, status)
        contents.append(part)
        content = "(The document is attached above.)"
    elif item.url:
        tools = [types.Tool(url_context=types.UrlContext())]
        content = f"Read this web page with the URL context tool: {item.url}"
    else:
        raise GeminiError("Text item has no content.")

    try:
        await status("Reading…")
        contents.append(
            ctx.render() + "\n" + TEXT_TASK.format(label=item.label, note=item.note or "(none)", content=content)
        )
        analysis, resp = await gem.generate_structured(
            model=settings.model_analyze,
            contents=contents,
            schema=SourceAnalysis,
            task="text",
            system=ANALYZER_SYSTEM.format(language=settings.language),
            tools=tools,
            thinking=settings.analyze_thinking,
        )
    finally:
        await gem.delete_file(uploaded)
    web = web_sources(resp) if tools else []
    return AnalysisResult(
        item=item,
        analysis=analysis,
        markdown=render_source_markdown(item, analysis, ctx.name, web=web),
        model=settings.model_analyze,
        web_sources=web,
    )
