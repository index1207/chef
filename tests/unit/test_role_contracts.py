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

from tests.unit.role_setup import declaration

from tests.support import scenario
