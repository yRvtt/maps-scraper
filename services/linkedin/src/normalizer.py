"""URL canonicalization and multi-schema LinkedIn profile normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlparse

LINKEDIN_IN_RE = re.compile(r"/(?:in|pub)/([^/?#]+)", re.IGNORECASE)


@dataclass
class NormalizedExperience:
    company_name: str | None = None
    company_url: str | None = None
    title: str | None = None
    location: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    is_current: bool = False
    description: str | None = None


@dataclass
class NormalizedEducation:
    school_name: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    start_year: str | None = None
    end_year: str | None = None


@dataclass
class NormalizedProfile:
    public_id: str
    linkedin_url: str
    full_name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    headline: str | None = None
    about: str | None = None
    location: str | None = None
    country: str | None = None
    industry: str | None = None
    current_company: str | None = None
    current_role: str | None = None
    email: str | None = None
    website: str | None = None
    profile_pic_url: str | None = None
    connections_count: int | None = None
    followers_count: int | None = None
    source: str = "unknown"
    tags: str | None = None
    experiences: list[NormalizedExperience] = field(default_factory=list)
    educations: list[NormalizedEducation] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    raw_json: dict[str, Any] = field(default_factory=dict)


def normalize_linkedin_url(raw_url: str) -> tuple[str, str]:
    """Return (public_id, canonical_url) from a LinkedIn URL or slug.

    Raises ValueError if the input cannot be parsed as a LinkedIn profile.
    """
    text = (raw_url or "").strip()
    if not text:
        raise ValueError("URL do LinkedIn vazia.")

    # Allow bare public_id (e.g., "joao-silva")
    if "://" not in text and "linkedin.com" not in text.lower() and "/" not in text:
        slug = unquote(text).strip().strip("/").lower()
        if not slug or len(slug) < 2:
            raise ValueError(f"Slug do LinkedIn invalido: {raw_url!r}")
        return slug, f"https://www.linkedin.com/in/{slug}"

    if not text.lower().startswith(("http://", "https://")):
        text = "https://" + text

    parsed = urlparse(text)
    host = (parsed.netloc or "").lower()
    if "linkedin.com" not in host:
        raise ValueError(f"Dominio nao pertence ao LinkedIn: {raw_url!r}")

    match = LINKEDIN_IN_RE.search(parsed.path or "")
    if not match:
        raise ValueError(f"URL nao parece ser um perfil (/in/...): {raw_url!r}")

    public_id = unquote(match.group(1)).strip().strip("/").lower()
    if not public_id:
        raise ValueError(f"Nao foi possivel extrair public_id de: {raw_url!r}")

    canonical = f"https://www.linkedin.com/in/{public_id}"
    return public_id, canonical


def _pick(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, "", []):
            return data[key]
    lower_map = {str(k).strip().lower(): v for k, v in data.items()}
    for key in keys:
        lk = key.strip().lower()
        if lk in lower_map and lower_map[lk] not in (None, "", []):
            return lower_map[lk]
    return None


def _as_str(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, dict):
        for k in ("text", "name", "title", "value", "country", "city", "default"):
            if val.get(k):
                return str(val[k]).strip()
        return None
    text = str(val).strip()
    return text or None


def _as_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    digits = re.sub(r"[^\d]", "", str(val))
    return int(digits) if digits else None


MONTH_NAME_MAP = {
    "jan": 1, "january": 1, "janeiro": 1,
    "feb": 2, "february": 2, "fev": 2, "fevereiro": 2,
    "mar": 3, "march": 3, "marco": 3, "março": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mai": 5, "maio": 5,
    "jun": 6, "june": 6, "junho": 6,
    "jul": 7, "july": 7, "julho": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "set": 9, "setembro": 9,
    "oct": 10, "october": 10, "out": 10, "outubro": 10,
    "nov": 11, "november": 11, "novembro": 11,
    "dec": 12, "december": 12, "dez": 12, "dezembro": 12,
}


def _parse_month(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if 1 <= val <= 12 else None
    text = str(val).strip().rstrip(".").lower()
    if text.isdigit():
        num = int(text)
        return num if 1 <= num <= 12 else None
    return MONTH_NAME_MAP.get(text)


def _format_date_obj(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        return val.strip() or None
    if isinstance(val, dict):
        if val.get("text"):
            return str(val["text"]).strip()
        year_raw = val.get("year")
        month_raw = val.get("month")
        year_int: int | None = None
        if year_raw is not None:
            digits = re.sub(r"[^\d]", "", str(year_raw))
            if digits:
                year_int = int(digits)
        month_int = _parse_month(month_raw)
        if year_int and month_int:
            return f"{year_int:04d}-{month_int:02d}"
        if year_int and month_raw:
            return f"{month_raw} {year_int}"
        if year_int:
            return str(year_int)
        if month_raw:
            return str(month_raw).strip()
        return None
    return str(val).strip() or None


def _parse_experiences(raw: dict[str, Any]) -> list[NormalizedExperience]:
    items = _pick(raw, "experiences", "experience", "positions", "workExperience")
    if not isinstance(items, list):
        return []

    results: list[NormalizedExperience] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _as_str(_pick(item, "title", "position", "role", "subtitle"))
        company = _as_str(_pick(item, "companyName", "company", "organization", "company_name"))
        company_url = _as_str(_pick(item, "companyUrl", "companyLinkedinUrl", "company_url"))
        location = _as_str(_pick(item, "location", "jobLocation", "geoLocationName"))
        start = _format_date_obj(_pick(item, "startDate", "startedOn", "start_date", "from"))
        end = _format_date_obj(_pick(item, "endDate", "endedOn", "end_date", "to"))
        desc = _as_str(_pick(item, "description", "summary"))

        is_current = bool(item.get("isCurrent") or item.get("is_current"))
        if not is_current and (end is None or str(end).lower() in ("present", "atual", "current")):
            is_current = bool(start or title or company)

        if any([title, company, desc]):
            results.append(
                NormalizedExperience(
                    company_name=company,
                    company_url=company_url,
                    title=title,
                    location=location,
                    start_date=start,
                    end_date=end,
                    is_current=is_current,
                    description=desc,
                )
            )
    return results


def _parse_educations(raw: dict[str, Any]) -> list[NormalizedEducation]:
    items = _pick(raw, "educations", "education", "schools")
    if not isinstance(items, list):
        return []

    results: list[NormalizedEducation] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        school = _as_str(_pick(item, "schoolName", "school", "institution", "title", "school_name"))
        degree = _as_str(_pick(item, "degreeName", "degree", "subtitle"))
        field_of_study = _as_str(_pick(item, "fieldOfStudy", "field_of_study", "major"))
        start_year = _format_date_obj(_pick(item, "startDate", "startYear", "start_year"))
        end_year = _format_date_obj(_pick(item, "endDate", "endYear", "end_year"))

        if any([school, degree, field_of_study]):
            results.append(
                NormalizedEducation(
                    school_name=school,
                    degree=degree,
                    field_of_study=field_of_study,
                    start_year=start_year,
                    end_year=end_year,
                )
            )
    return results


def _parse_skills(raw: dict[str, Any]) -> list[str]:
    items = _pick(raw, "skills", "topSkills", "skillList")
    if isinstance(items, str):
        parts = [p.strip() for p in re.split(r"[,;|•]", items) if p.strip()]
        return list(dict.fromkeys(parts))
    if not isinstance(items, list):
        return []

    skills: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = _as_str(item.get("name") or item.get("title") if isinstance(item, dict) else item)
        if name:
            key = name.lower()
            if key not in seen:
                seen.add(key)
                skills.append(name)
    return skills


def normalize_profile_payload(
    raw: dict[str, Any],
    *,
    source: str = "unknown",
    fallback_url: str | None = None,
    tags: str | None = None,
) -> NormalizedProfile:
    """Normalize heterogeneous LinkedIn JSON/CSV records into NormalizedProfile.

    Compatible with popular Apify Actors (dev_fusion, harvestapi, apimaestro),
    standard CSV/JSON imports, and LinkedIn data exports.
    """
    raw_url = _as_str(
        _pick(
            raw,
            "linkedinUrl",
            "linkedin_url",
            "profileUrl",
            "profile_url",
            "url",
            "publicIdentifier",
            "public_id",
        )
    ) or fallback_url

    if not raw_url:
        raise ValueError("Registro sem URL ou public_id do LinkedIn.")

    public_id, canonical_url = normalize_linkedin_url(raw_url)

    first_name = _as_str(_pick(raw, "firstName", "first_name", "First Name"))
    last_name = _as_str(_pick(raw, "lastName", "last_name", "Last Name"))
    full_name = _as_str(_pick(raw, "fullName", "full_name", "name", "Name"))
    if not full_name and (first_name or last_name):
        full_name = " ".join(part for part in (first_name, last_name) if part)

    headline = _as_str(_pick(raw, "headline", "title", "occupation", "jobTitle", "Headline"))
    about = _as_str(_pick(raw, "about", "summary", "bio", "description"))

    location_obj = _pick(raw, "location", "addressWithCountry", "geoLocationName", "city", "Location")
    if isinstance(location_obj, dict):
        location = _as_str(
            location_obj.get("linkedinText")
            or location_obj.get("parsed", {}).get("text")
            or location_obj.get("city")
            or location_obj.get("country")
        )
        country = _as_str(
            location_obj.get("country")
            or location_obj.get("parsed", {}).get("country")
            or _pick(raw, "country", "addressCountryOnly", "countryCode")
        )
    else:
        location = _as_str(location_obj)
        country = _as_str(_pick(raw, "country", "addressCountryOnly", "countryCode", "Country"))

    industry = _as_str(_pick(raw, "industry", "industryName", "Industry"))
    email = _as_str(_pick(raw, "email", "emailAddress", "Email Address", "Email"))
    if not email and isinstance(raw.get("emails"), list) and raw["emails"]:
        email = _as_str(raw["emails"][0])
    website = _as_str(_pick(raw, "website", "personalWebsite", "blog"))
    pic_raw = _pick(raw, "profilePic", "profilePicHighQuality", "photo", "profilePicture", "avatar", "profile_pic_url")
    profile_pic = _as_str(pic_raw.get("url") if isinstance(pic_raw, dict) else pic_raw)

    connections = _as_int(_pick(raw, "connections", "connectionsCount", "connections_count"))
    followers = _as_int(_pick(raw, "followers", "followersCount", "followerCount", "followers_count"))

    experiences = _parse_experiences(raw)
    educations = _parse_educations(raw)
    skills = _parse_skills(raw)

    current_company = _as_str(
        _pick(raw, "companyName", "currentCompany", "current_company", "Company")
    )
    current_role = _as_str(
        _pick(raw, "jobTitle", "currentRole", "current_role", "Position")
    )
    if not current_company and isinstance(raw.get("currentPosition"), list) and raw["currentPosition"]:
        cp0 = raw["currentPosition"][0]
        if isinstance(cp0, dict):
            current_company = _as_str(cp0.get("companyName"))

    if experiences:
        primary_exp = next((e for e in experiences if e.is_current), experiences[0])
        if not current_company:
            current_company = primary_exp.company_name
        if not current_role:
            current_role = primary_exp.title

    return NormalizedProfile(
        public_id=public_id,
        linkedin_url=canonical_url,
        full_name=full_name,
        first_name=first_name,
        last_name=last_name,
        headline=headline,
        about=about,
        location=location,
        country=country,
        industry=industry,
        current_company=current_company,
        current_role=current_role,
        email=email,
        website=website,
        profile_pic_url=profile_pic,
        connections_count=connections,
        followers_count=followers,
        source=source,
        tags=tags,
        experiences=experiences,
        educations=educations,
        skills=skills,
        raw_json=raw,
    )
