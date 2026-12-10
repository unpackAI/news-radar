"""Recognize claims with enough in common to group their coverage."""

import re
import unicodedata


COMPANIES = {
    "amazon": "amazon", "亚马逊": "amazon",
    "apple": "apple", "苹果": "apple",
    "google": "google", "谷歌": "google", "谷歌公司": "google",
    "microsoft": "microsoft", "微软": "microsoft",
}
OUTLETS = {
    "bloomberg": "bloomberg.com", "bloomberg news": "bloomberg.com", "彭博": "bloomberg.com", "彭博社": "bloomberg.com",
    "reuters": "reuters.com", "路透": "reuters.com", "路透社": "reuters.com",
}
COMPANY_PREFIX = re.compile(
    r"^(amazon|apple|google|microsoft)\b\s+|^(亚马逊|苹果|谷歌公司|谷歌|微软)\s*"
)
SOURCE_CREDIT = re.compile(r"\((?P<credit>[^()]*)\)\s*[.。]?$")
INLINE_CREDIT = re.compile(r"\baccording to (bloomberg|reuters)\b|据(彭博|路透)")
YEAR = re.compile(r"(?<![0-9])20[0-9]{2}(?![0-9])")
ENGLISH_PRODUCT = r"mobile (?:alexa )?ai (?:devices?|gadgets?|hardware)\b"
ENGLISH_PLAN = re.compile(
    r'(?:(?:svp|ceo|chief executive officer) [^,.;:]{1,40} says (?:the company|it) |says (?:it|the company) )?'
    r'plans? (?:to (?:launch|release|introduce|bring out) |[^.;:]{1,100}, including a push into )'
    rf'(?:a (?:new )?(?:range|line|series) of )?{ENGLISH_PRODUCT}'
    r'(?: ["“]for sure["”])? (?:in|starting in) (20[0-9]{2})\b'
)
CHINESE_PLAN = re.compile(
    r'计划\s*(?:从|于|在)?\s*(20[0-9]{2})\s*年\s*(?:开始|起)?\s*(?:推出|发布)'
    r'\s*(?:["“]?一系列["”]?\s*)?移动\s*(?:alexa\s*)?ai\s*(?:设备|硬件)'
)
UNCERTAIN_OR_REVERSED = re.compile(
    r"\b(?:could|might|rumou?rs?|allegedly|denies|denied|cancel(?:s|led|ed)?|not|never)\b"
    r"|可能|传闻|据传|否认|取消|不会|不计划"
)


def product_plan_key(report) -> tuple[str, ...] | None:
    """Return the credited outlet, company, kind and launch year for explicit plans."""
    title = " ".join(unicodedata.normalize("NFKC", report["title"]).casefold().split())
    credit = SOURCE_CREDIT.search(title)
    company = COMPANY_PREFIX.match(title)
    if not credit or not company:
        return None

    authors = [part.strip() for part in credit["credit"].split("/")]
    outlet = OUTLETS.get(authors[-1])
    if not outlet or len(authors) > 2 or (len(authors) == 2 and authors[0] in OUTLETS):
        return None

    claim = title[company.end():credit.start()].strip()
    if UNCERTAIN_OR_REVERSED.search(claim) or len(set(YEAR.findall(claim))) != 1:
        return None
    if any(OUTLETS[english or chinese] != outlet for english, chinese in INLINE_CREDIT.findall(claim)):
        return None
    plan = (ENGLISH_PLAN if company[1] else CHINESE_PLAN).match(claim)
    if not plan:
        return None
    year = plan[1]
    published_year = report["published_at"][:4]
    if not published_year.isdecimal() or year < published_year:
        return None
    return outlet, COMPANIES[company[1] or company[2]], "planned mobile AI device launch", year
