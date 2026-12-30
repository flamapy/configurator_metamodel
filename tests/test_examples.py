"""The example of the installation of Ubuntu: it is right, and shows what it is meant to show."""
from pathlib import Path
from typing import Any, Optional

import pytest

from examples.ubuntu_installation import PROFILES, UVL_FILE, create_configurator
from flamapy.metamodels.configurator_metamodel.operations import Configure
from flamapy.metamodels.configurator_metamodel.transformation import ConfiguratorToFm
from flamapy.metamodels.fm_metamodel.transformations import UVLWriter
from tests.conftest import requires_z3

pytestmark = requires_z3


def _start(profile: Optional[str] = None, *answers: dict[str, Any]) -> Configure:
    operation = Configure(profile=profile, solver="z3").execute(create_configurator())
    assert operation.start() == {}
    for answer in answers:
        assert operation.answer_question(answer), (answer, operation.feedback)
    return operation


def test_the_uvl_is_the_one_of_the_example(tmp_path: Path) -> None:
    path = tmp_path / "ubuntu.uvl"
    UVLWriter(str(path), ConfiguratorToFm(create_configurator()).transform()).transform()
    assert path.read_text() == UVL_FILE.read_text(), "Run python examples/ubuntu_installation.py"


def test_everything_can_be_chosen() -> None:
    session = _start().session
    assert [name for name in session.options_by_name
            if not session.solver_backend.is_consistent({name: True})] == []


@pytest.mark.parametrize("profile, first", [
    (None, "Languages"), ("beginner", "Languages"), ("developer", "Development"),
    ("gamer", "Games"), ("administrator", "Services"), ("privacy", "Protection")])
def test_each_profile_starts_in_its_place_and_can_be_completed(
        profile: Optional[str], first: str) -> None:
    operation = _start(profile)
    assert operation.get_current_question().name == first
    assert operation.complete()
    assert operation.get_summary()["isValidAsIs"]


def test_all_the_profiles_are_tested() -> None:
    assert [profile.name for profile in PROFILES] == [
        "beginner", "developer", "gamer", "administrator", "privacy"]


def test_the_partitions_have_to_fit_on_the_disk() -> None:
    operation = _start(None, {"Ram": 16, "Disk": 500}, {"DualBoot": True}, {"WindowsSpace": 200},
                       {"Custom": True})
    assert not operation.answer_question({"Root": 100, "Home": 250})
    assert operation.feedback.conflict == {
        "Disk": 500, "WindowsSpace": 200, "Root": 100, "Home": 250}
    assert operation.answer_question({"Root": 100, "Home": 200})


def test_the_programs_have_to_fit_in_the_memory() -> None:
    operation = _start(None, {"Ram": 10, "Disk": 500}, {"Desktop": True}, {"Gnome": True})
    assert operation.explain("Animation") == {"Ram": 10, "Gnome": True}
    operation = _start(None, {"Ram": 10, "Disk": 500}, {"Desktop": True}, {"Xfce": True})
    assert operation.answer_question({"Animation": True})


def test_hibernation_needs_swap_and_no_secure_boot() -> None:
    operation = _start(None, {"Ram": 16, "Disk": 500, "Laptop": True}, {"SecureBoot": True})
    assert not operation.answer_question({"Hibernation": True})
    assert operation.feedback.conflict == {"SecureBoot": True, "Hibernation": True}
    assert {"SecureBoot": True} in operation.feedback.repairs
    assert operation.answer_question({"Hibernation": True}, retract=["SecureBoot"])
    result = operation.get_result()
    assert result["Swap"] and result["Custom"] and result["Ext4"] is None
    assert not operation.answer_question({"Root": 50, "Swap": 8})
    assert operation.answer_question({"Root": 50, "Swap": 16})


def test_distant_answers_have_consequences() -> None:
    operation = _start("developer", {"SecureBoot": True}, {"VirtualBox": True, "VsCode": True})
    effects = {effect["name"]: effect["value"] for effect in operation.feedback.effects}
    assert effects["ModuleKey"] is True
    assert operation.get_result()["ExternalSources"] is True


def test_the_server_is_unlocked_only_if_it_is_encrypted() -> None:
    operation = _start("privacy", {"Server": True})
    assert operation.get_result()["RemoteUnlock"] is True
    operation = _start(None, {"Server": True})
    assert operation.get_result()["RemoteUnlock"] is None


def test_the_user_cannot_be_root() -> None:
    account = {"ComputerName": "tux", "TimeZone": "Europe/Madrid"}
    operation = _start()
    assert not operation.answer_question({"UserName": "root", **account})
    assert operation.answer_question({"UserName": "ada", **account})
