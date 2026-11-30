"""Shared structure policy for optional player-supplied project names."""
import re


PROJECT_NAME_PATTERN = r'^(.+?)[\s_+\-]*v?\d+(?:\.\d+)*(?:[-_][A-Za-z][A-Za-z0-9.]*)?[\s_+\-]*(?:NeoForge|Forge|Fabric|Quilt|Vanilla|原版)[\s_+\-]*v?\d+(?:\.\d+)+(?:[-_][A-Za-z][A-Za-z0-9.]*)?$'
PROJECT_NAME_ERROR = '请按“整合包名 + 版本号 + Forge/Fabric 版本号”命名，或留空自动命名'
_PROJECT_NAME = re.compile(PROJECT_NAME_PATTERN, re.IGNORECASE)
_FOLDER_CHARACTERS = re.compile(r'[\x00-\x1f\\/:*?"<>|%&^!]')


def normalize_project_name(value):
    """Apply the folder character substitutions before checking structure.

    This intentionally does not truncate: validation uses the complete submitted
    name, while the existing filesystem naming policy owns any length limit.
    """
    return _FOLDER_CHARACTERS.sub('_', value.strip()).strip(' .')


def valid_project_name(value):
    if not isinstance(value, str):
        return False
    if not value.strip():
        return True
    if len(value)>80:
        return False
    match = _PROJECT_NAME.fullmatch(normalize_project_name(value))
    return bool(match and any(character.isalpha() for character in match[1]))
