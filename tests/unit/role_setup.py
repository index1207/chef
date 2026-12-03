import copy

import json

import ntpath

import os

import posixpath

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.guards import adapters

from chef.roles import bindings, contracts

def declaration(tmp_path):
    reference = tmp_path / "reference.md"
    reference.write_text("Reference", encoding="utf-8")
    return {
        "schema": 1,
        "roles": {"implement": "default-builder", "review": "default-reviewer"},
        "taskContracts": {
            "package": {
                "roles": {"implement": "package-builder", "review": "package-reviewer"},
                "allowedPaths": ["packages/**"],
                "readOnlySources": {str(reference): "a" * 64},
                "requiredTools": ["Read"],
                "requiredCapabilities": ["read.file"],
                "verifyGrades": ["package-pass"],
            },
            "guide": {
                "roles": {"implement": "guide-builder", "review": "guide-reviewer"},
                "allowedPaths": ["guides/**"],
                "verifyGrades": ["guide-pass"],
            },
        },
    }
