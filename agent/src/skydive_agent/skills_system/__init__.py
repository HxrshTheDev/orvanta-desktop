"""Extensible declarative Skills Ecosystem for Skydive."""

from __future__ import annotations

from .manager import SkillManager, builtin_skills_dir
from .schema import (
    SKILL_SCHEMA_VERSION,
    LoadedSkill,
    SkillCommandDef,
    SkillManifest,
    SkillValidationError,
    SkillWorkflowDef,
    SkillWorkflowStep,
)
from .suggestions import build_command_suggestions, list_recent_commands, record_recent_command
from .user_workflows import UserWorkflowStore

__all__ = [
    "LoadedSkill",
    "SKILL_SCHEMA_VERSION",
    "SkillCommandDef",
    "SkillManager",
    "SkillManifest",
    "SkillValidationError",
    "SkillWorkflowDef",
    "SkillWorkflowStep",
    "UserWorkflowStore",
    "build_command_suggestions",
    "builtin_skills_dir",
    "list_recent_commands",
    "record_recent_command",
]
