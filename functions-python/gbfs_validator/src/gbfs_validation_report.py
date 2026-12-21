"""
Reads a GBFS Validator API (gbfs-validator-java) result.

Counting and grouping follow the Mobility Database web validator
(mobilitydatabase-web, src/app/screens/GbfsValidator/errorGrouping.ts and
validationSummary.ts), so the error count shown on a feed page matches the
count the validator page shows for the same feed.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List

GbfsFile = Dict[str, Any]

_INDEX_SEGMENT = re.compile(r"/\d+(?=/|$)")
_ENUM_MESSAGE = re.compile(r"^(.*?) is not a valid enum value$")
_ENUM_GROUP_MESSAGE = "is not a valid enum value"
# Width of the gbfsnotice text columns other than message.
_NOTICE_COLUMN_LENGTH = 255
# Width of gbfsvalidationreport.validator_version. Staging can run builds such as
# 2.0.68-SNAPSHOT, and a value that does not fit would roll back the feed's whole update.
_VERSION_COLUMN_LENGTH = 10


@dataclass(frozen=True)
class NoticeGroup:
    gbfs_file: str
    keyword: str
    message: str
    schema_path: str
    count: int


def _summary(result: Any) -> Dict[str, Any]:
    summary = result.get("summary") if isinstance(result, dict) else None
    return summary if isinstance(summary, dict) else {}


def result_files(result: Any) -> List[GbfsFile]:
    files = _summary(result).get("files")
    if not isinstance(files, list):
        return []
    return [file for file in files if isinstance(file, dict)]


def validator_version(result: Any) -> str | None:
    version = _summary(result).get("validatorVersion")
    return str(version)[:_VERSION_COLUMN_LENGTH] if version else None


def normalize_instance_path(path: str) -> str:
    """/stations/8/items/2 -> /stations/*/items/*"""
    return _INDEX_SEGMENT.sub("/*", path)


def remove_path_from_message(message: str, path: str) -> str:
    """'#/data/stations/0/x: expected type: Boolean' -> 'expected type: Boolean'"""
    if path:
        message = message.replace(path, "")
    return re.sub(r"\s{2,}", " ", message).strip().lstrip(":").strip()


def distinct_files(files: List[GbfsFile]) -> List[GbfsFile]:
    """Drops exact repeats: a feed listing gbfs.json in its own feeds is reported twice."""
    seen = set()
    distinct = []
    for file in files:
        key = (
            file.get("name") or "",
            file.get("language") or "",
            file.get("url") or "",
        )
        if key not in seen:
            seen.add(key)
            distinct.append(file)
    return distinct


def without_language_repeats(files: List[GbfsFile]) -> List[GbfsFile]:
    """
    Keeps each error once across the language copies of a file: a multilingual
    pre-v3 feed publishes one copy per language and the validator reports the
    same problem in every copy.
    """
    seen = set()

    def first_time(key) -> bool:
        if key in seen:
            return False
        seen.add(key)
        return True

    deduplicated = []
    for file in distinct_files(files):
        name = file.get("name") or ""
        deduplicated.append(
            {
                **file,
                "errors": [
                    error
                    for error in file.get("errors") or []
                    if first_time(
                        (
                            "e",
                            name,
                            error.get("instancePath") or "",
                            error.get("message") or "",
                        )
                    )
                ],
                "systemErrors": [
                    error
                    for error in file.get("systemErrors") or []
                    if first_time(
                        (
                            "s",
                            name,
                            error.get("error") or "",
                            error.get("message") or "",
                        )
                    )
                ],
            }
        )
    return deduplicated


def total_errors_count(files: List[GbfsFile]) -> int:
    """Schema errors only: system errors (fetch or parse failures) are not counted."""
    return sum(len(file["errors"]) for file in without_language_repeats(files))


def all_files_have_system_errors(files: List[GbfsFile]) -> bool:
    """Nothing could be loaded, so the result says nothing about the feed."""
    return len(files) > 0 and all(file.get("systemErrors") for file in files)


def loaded_file_names(files: List[GbfsFile]) -> List[str]:
    """Files the validator could load, by GBFS file name (e.g. vehicle_status)."""
    return sorted(
        {
            file["name"]
            for file in distinct_files(files)
            if file.get("name") and not file.get("systemErrors")
        }
    )


def notice_groups(files: List[GbfsFile]) -> List[NoticeGroup]:
    """
    Errors grouped per file the way the web validator groups them: by the
    instance path with indexes replaced by '*' and the message without that
    path, with enum errors that differ only in the rejected value merged.
    The counts add up to total_errors_count.
    """
    groups: List[NoticeGroup] = []
    for file in without_language_repeats(files):
        by_key: Dict[str, Dict[str, Any]] = {}
        for error in file["errors"]:
            path = error.get("instancePath") or ""
            message = remove_path_from_message(error.get("message") or "", path)
            group_message = (
                _ENUM_GROUP_MESSAGE if _ENUM_MESSAGE.match(message) else message
            )
            key = f"{normalize_instance_path(path)}::{group_message}"
            group = by_key.get(key)
            if group is None:
                group = by_key[key] = {
                    "keyword": error.get("keyword") or "",
                    "schema_path": error.get("schemaPath") or "",
                    "message": message,
                    "count": 0,
                }
            if group["message"] != message:
                group["message"] = group_message
            group["count"] += 1
        groups.extend(
            NoticeGroup(
                gbfs_file=(file.get("name") or "")[:_NOTICE_COLUMN_LENGTH],
                keyword=group["keyword"][:_NOTICE_COLUMN_LENGTH],
                message=group["message"],
                schema_path=group["schema_path"][:_NOTICE_COLUMN_LENGTH],
                count=group["count"],
            )
            for group in by_key.values()
        )
    return groups
