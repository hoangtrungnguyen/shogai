"""Structured-output schemas Gemini fills in for each pipeline stage."""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field, create_model

Category = Literal[
    "identity",
    "personality",
    "communication",
    "interests",
    "preferences",
    "values",
    "work_education",
    "relationships",
    "life_events",
    "appearance",
    "health_wellbeing",
    "relationship_with_user",
    "other",
]

Certainty = Literal["confirmed", "likely", "uncertain"]


class Observation(BaseModel):
    category: Category
    statement: str = Field(description="One atomic fact or inference about the subject, as a standalone sentence.")
    evidence: str = Field(description="What in the source supports it: a short quote, visual detail, or timestamp.")
    certainty: Certainty = Field(
        description="confirmed = directly stated or clearly shown; likely = reasonable inference; uncertain = weak signal."
    )
    when: str | None = Field(default=None, description="Date or period it refers to, if known (e.g. '2024-06', 'summer 2023').")
    sensitive: bool = Field(
        default=False,
        description="True if it concerns health, religion, sexuality, politics, finances or similar private matters.",
    )


class PersonMention(BaseModel):
    name: str = Field(description="Name, or a short description if unnamed (e.g. 'woman in red jacket').")
    relation_to_subject: str = Field(description="How they relate to the subject, if known (e.g. 'sister', 'coworker', 'unknown').")


class SourceAnalysis(BaseModel):
    title: str = Field(description="Short descriptive title for this source, at most 8 words.")
    summary: str = Field(description="2-4 sentences on what this source reveals about the subject.")
    about_subject: bool = Field(description="False if the source does not appear to concern the subject at all.")
    observations: list[Observation] = Field(description="Atomic observations about the subject.")
    people: list[PersonMention] = Field(default_factory=list, description="Other people appearing or mentioned.")
    open_questions: list[str] = Field(default_factory=list, description="Useful things to ask or verify later.")


class ImageAnalysis(SourceAnalysis):
    image_type: Literal[
        "photo_of_person", "group_photo", "screenshot_chat", "screenshot_social", "document", "object_or_place", "other"
    ]
    is_portrait: bool = Field(
        description="True only if this is a clear photo in which the subject is the main person, usable as a profile picture."
    )
    visible_text: str | None = Field(default=None, description="Relevant text visible in the image (OCR), condensed.")


class KeyMoment(BaseModel):
    timestamp: str = Field(description="MM:SS (or H:MM:SS) position in the recording.")
    description: str


class MediaAnalysis(SourceAnalysis):
    key_moments: list[KeyMoment] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list, description="Notable verbatim quotes from the subject, if speech is present.")


class PaperClaim(BaseModel):
    claim: str = Field(description="A key claim or finding, stated precisely (include effect sizes / samples when given).")
    location: str | None = Field(default=None, description="Section or page where it appears.")
    relevance: str = Field(description="Why this claim matters for understanding or relating to the subject.")


class AcademicExtraction(SourceAnalysis):
    paper_title: str
    authors: list[str]
    year: str | None = None
    venue: str | None = Field(default=None, description="Journal, conference, or 'preprint (arXiv)' etc.")
    identifier: str | None = Field(default=None, description="DOI, arXiv id or URL if present.")
    subject_relation: Literal["author", "mentioned", "topic_relevant", "unrelated"]
    subject_role: str | None = Field(default=None, description="E.g. 'first author, affiliated with X University'.")
    key_claims: list[PaperClaim] = Field(description="The 3-6 most important claims.")
    methodology: str = Field(description="Design, sample, measures and stated limitations, in 2-4 sentences.")
    credibility_flags: list[str] = Field(
        default_factory=list,
        description="Concerns such as: preprint/not peer reviewed, small or unrepresentative sample, conflicts of interest.",
    )


class ClaimCheck(BaseModel):
    claim: str
    verdict: Literal["supported", "partially_supported", "contested", "contradicted", "unverifiable"]
    explanation: str = Field(description="1-3 sentences naming the evidence (replications, reviews, reputable sources).")


class FactCheck(BaseModel):
    publication_status: str = Field(
        description="Peer-review status and venue, plus any retraction, correction or notable criticism. Say if unverifiable."
    )
    authorship_check: str | None = Field(
        default=None, description="Whether the subject is confirmed as an author, with affiliation, if relevant."
    )
    checks: list[ClaimCheck]
    applicability: str = Field(
        description="How far the findings can be applied to the subject as an individual (population vs individual)."
    )
    overall: str = Field(description="One-paragraph overall assessment of reliability.")


# What an analysis says when the subject is an organization: for_org() swaps these into the schemas above.
OrgCategory = Literal[
    "identity",
    "products_services",
    "people_roles",
    "culture",
    "milestones",
    "contact",
    "relationship_with_user",
    "other",
]


class OrgObservation(Observation):
    category: OrgCategory
    statement: str = Field(
        description="One atomic fact or inference about the organization, as a standalone sentence. For one about "
        "someone in it, name them.")


class OrgPersonMention(PersonMention):
    name: str = Field(description="Their full name, as written. Leave out people without a name.")
    relation_to_subject: str = Field(
        description="What they do there (e.g. 'CTO', 'recruiter', 'student'), or how they relate to it; 'unknown' if not said.")
    member: bool = Field(description="True if they work, study or are a member there; false if they only have to do with it "
                                     "(a customer, a supplier, a journalist…).")


Analysis = TypeVar("Analysis", bound=SourceAnalysis)


@lru_cache
def for_org(schema: type[Analysis]) -> type[Analysis]:
    """The same analysis, of an organization: categories that fit one, and who is part of it."""
    return create_model(
        f"Org{schema.__name__}", __base__=schema,
        observations=(list[OrgObservation], Field(description="Atomic observations about the organization and its people.")),
        people=(list[OrgPersonMention], Field(default_factory=list, description="Everyone the source names.")),
    )


class ProfileUpdate(BaseModel):
    summary: str = Field(description="One sentence (max 25 words) describing who this person is to the user.")
    relationship: str | None = Field(
        default=None, description="Relationship to the user if known, e.g. 'college friend', 'manager', 'sister'."
    )
    aliases: list[str] = Field(default_factory=list, description="Nicknames or other names the person goes by.")
    tags: list[str] = Field(default_factory=list, description="3-8 short lowercase tags (interests, contexts).")
    profile_markdown: str = Field(
        description="The complete updated profile body in Markdown, starting with '# <Name>'. "
        "No YAML frontmatter and no 'Source Log' section."
    )
    changes: list[str] = Field(default_factory=list, description="Short bullets describing what changed in this update.")


_AS_WRITTEN = "copied exactly as a source gives it. Null if no source does, or if it is one person's rather than the organization's."


class OrgUpdate(ProfileUpdate):
    """The merged profile of an organization, with its contact details where the sources give them."""

    summary: str = Field(description="One sentence (max 25 words): what this organization is, and what it is to the user.")
    relationship: str | None = Field(
        default=None, description="What it is to the user if known, e.g. 'employer', 'client', 'university', 'landlord'.")
    aliases: list[str] = Field(default_factory=list, description="Its other names: abbreviations, brands, former names.")
    tags: list[str] = Field(default_factory=list, description="3-8 short lowercase tags (industry, products, contexts).")
    website: str | None = Field(default=None, description=f"Its website, {_AS_WRITTEN}")
    phone: str | None = Field(default=None, description=f"Its main phone number, {_AS_WRITTEN}")
    email: str | None = Field(default=None, description=f"Its general e-mail address, {_AS_WRITTEN}")
    address: str | None = Field(default=None, description=f"Its main address, {_AS_WRITTEN}")


ResourceType = Literal["paper", "book", "chapter", "textbook", "thesis", "report", "course", "lecture", "other"]


class FoundResource(BaseModel):
    note: int = Field(description="Number of the NOTE header the mention appears in.")
    quote: str = Field(
        description="The exact text copied character-for-character from that note that mentions the resource "
        "(one line, at most ~200 characters)."
    )
    title: str = Field(description="Title as best identified; keep the original language.")
    type: ResourceType
    authors: list[str] = Field(default_factory=list)
    year: str | None = None
    field: str | None = Field(default=None, description="Discipline, e.g. 'psychology', 'economics', 'Japanese language'.")
    identified: bool = Field(
        description="True if the full title, authors or year were completed from general knowledge rather than "
        "written in the note."
    )
    context: str = Field(description="One short sentence: how the note mentions it (recommended, gifted, studying…).")


class LibraryExtraction(BaseModel):
    resources: list[FoundResource] = Field(default_factory=list)


# ------------------------------------------------------------ sorting a folder
class FolderPerson(BaseModel):
    name: str = Field(description="The person's fullest name, copied exactly as written in a path or a text.")
    nicknames: list[str] = Field(
        default_factory=list, description="Other names a text gives this same person, copied exactly. Usually none.")
    relationship: str = Field(
        default="", description="What they are to the user, copied exactly from a folder name or a text; else empty.")


class FiledUnder(BaseModel):
    file: int = Field(description="Number of the FILE.")
    person: str = Field(default="", description="The name (as in `people`) of the ONE person it is about; empty if unsure.")
    reason: str = Field(default="", description="Only when person is empty: why, in at most 10 words.")


class FolderSorting(BaseModel):
    """Which person each file of a folder is about (FOLDER_SYSTEM)."""

    people: list[FolderPerson] = Field(default_factory=list)
    files: list[FiledUnder] = Field(default_factory=list, description="Every FILE of the request, once.")


# ----------------------------------------------------------------- green flags
FlagVerdict = Literal["green", "mostly_green", "mixed", "caution", "too_early"]
Confidence = Literal["high", "medium", "low"]
Likelihood = Literal["likely", "possible", "unlikely"]


def _source_ids() -> Any:
    return Field(default_factory=list, description="Ids of the notes that support it, e.g. ['s2', 's5']. Never invent ids.")


class Flag(BaseModel):
    flag: str = Field(description="The signal as a short label (at most 8 words), e.g. 'Keeps small promises'.")
    evidence: str = Field(description="1-2 sentences: what in the notes shows it (a behaviour, quote or event).")
    sources: list[str] = _source_ids()


class Trait(BaseModel):
    trait: str = Field(description="A characteristic as a short label (at most 5 words).")
    description: str = Field(description="1-2 sentences on how it shows, in this person's own situation.")
    sources: list[str] = _source_ids()


class Prediction(BaseModel):
    behavior: str = Field(description="What they will probably do, as one concrete sentence (a situation and a reaction).")
    likelihood: Likelihood
    reasoning: str = Field(description="1 sentence: the pattern in the notes this follows from.")
    sources: list[str] = _source_ids()


class Action(BaseModel):
    action: str = Field(description="One concrete thing the user can do, starting with a verb.")
    why: str = Field(description="1 sentence: why it suits this person and the user's intention.")
    when: str | None = Field(default=None, description="When or how soon, if it matters (e.g. 'this week', 'next time you meet').")


class FlagReport(BaseModel):
    """The Green flags reading of one person (FLAGS_SYSTEM)."""

    verdict: FlagVerdict = Field(
        description="green = clear green flag; mostly_green = good signs with small watch-outs; mixed = real good "
        "and bad signs; caution = the warning signs weigh more; too_early = too little in the notes to say."
    )
    confidence: Confidence = Field(description="How much the notes support the verdict (amount and directness of evidence).")
    summary: str = Field(description="2-3 sentences: the verdict and the main reasons, addressed to the user ('you').")
    green_flags: list[Flag] = Field(default_factory=list, description="Healthy signs, strongest first (0-6).")
    watch_outs: list[Flag] = Field(default_factory=list, description="Warning signs or open concerns, most serious first (0-6).")
    characteristics: list[Trait] = Field(default_factory=list, description="Their main characteristics (3-7).")
    predictions: list[Prediction] = Field(default_factory=list, description="Likely future behaviour (2-6).")
    actions: list[Action] = Field(default_factory=list, description="What the user should do toward them, most useful first (2-6).")
    unknowns: list[str] = Field(
        default_factory=list, description="Up to 4 things worth finding out to judge better, as short questions."
    )
