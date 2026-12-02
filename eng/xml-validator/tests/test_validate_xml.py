# SPDX-License-Identifier: Apache-2.0
# Licensed to the Ed-Fi Alliance under one or more agreements.
# The Ed-Fi Alliance licenses this file to you under the Apache License, Version 2.0.
# See the LICENSE and NOTICES files in the project root for more information.

"""Unit tests for validate_xml.py."""

import concurrent.futures
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from lxml import etree

import validate_xml as vx
from conftest import make_sample

SCRIPT = Path(vx.__file__).resolve()
FIXTURES = SCRIPT.parent / "testing"
GOOD_URI = "uri://ed-fi.org/GradeDescriptor#First"


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text)
    return path


# --------------------------------------------------------------------------
# ValidationError
# --------------------------------------------------------------------------


def test_validation_error_str_uses_basename_line_and_message():
    error = vx.ValidationError("/some/dir/Student.xml", 42, "boom")
    assert str(error) == "Student.xml\t42\tboom"
    assert (error.file_path, error.line_number, error.message) == (
        "/some/dir/Student.xml",
        42,
        "boom",
    )


# --------------------------------------------------------------------------
# Error collection and caches
# --------------------------------------------------------------------------


def test_add_error_groups_by_file_basename(validator):
    first = vx.ValidationError("/a/One.xml", 1, "x")
    second = vx.ValidationError("/b/One.xml", 2, "y")
    other = vx.ValidationError("/a/Two.xml", 3, "z")
    for e in (first, second, other):
        validator.add_error(e)
    assert validator.errors == {"One.xml": [first, second], "Two.xml": [other]}


def test_clear_caches_empties_everything(validator):
    validator._descriptor_cache["d"] = {("a", "b")}
    validator._schema_cache["s"] = object()
    validator.add_error(vx.ValidationError("f.xml", 1, "m"))
    validator.clear_caches()
    assert not validator._descriptor_cache
    assert not validator._schema_cache
    assert not validator.errors


# --------------------------------------------------------------------------
# _find_schema_file
# --------------------------------------------------------------------------


def test_find_schema_file_resolves_relative_to_xml_dir(tree, validator, parse):
    samples, schemas, _ = tree
    xml = write(samples, "ok.xml", make_sample())
    assert (
        validator._find_schema_file(xml, parse(xml)) == (schemas / "Test.xsd").resolve()
    )


def test_find_schema_file_without_schema_location(tree, validator, parse):
    xml = write(tree[0], "x.xml", '<Root xmlns="http://test"/>')
    assert validator._find_schema_file(xml, parse(xml)) is None


def test_find_schema_file_with_only_namespace_in_location(tree, validator, parse):
    xml = write(
        tree[0],
        "x.xml",
        make_sample(schema_location="").replace("http://test ", "http://test"),
    )
    assert validator._find_schema_file(xml, parse(xml)) is None


def test_find_schema_file_when_schema_missing_on_disk(tree, validator, parse):
    xml = write(tree[0], "x.xml", make_sample(schema_location="../XSD/Nope.xsd"))
    assert validator._find_schema_file(xml, parse(xml)) is None


def test_find_schema_file_swallows_unexpected_errors(tree, validator):
    assert validator._find_schema_file(tree[0] / "x.xml", object()) is None


# --------------------------------------------------------------------------
# validate_schema
# --------------------------------------------------------------------------


def test_validate_schema_valid_document_and_cache_reuse(tree, validator, parse):
    xml = write(tree[0], "ok.xml", make_sample("<Item>a</Item>"))
    validator.validate_schema(xml, parse(xml))
    assert validator.errors == {}
    assert len(validator._schema_cache) == 1
    cached = next(iter(validator._schema_cache.values()))

    # Second call takes the cache-hit branch and must not rebuild the schema.
    validator.validate_schema(xml, parse(xml))
    assert next(iter(validator._schema_cache.values())) is cached
    assert validator.errors == {}


def test_validate_schema_restores_cwd(tree, validator, parse):
    xml = write(tree[0], "ok.xml", make_sample())
    before = os.getcwd()
    validator.validate_schema(xml, parse(xml))
    assert os.getcwd() == before


def test_validate_schema_reports_each_schema_violation_with_line(
    tree, validator, parse
):
    xml = write(tree[0], "bad.xml", make_sample("<Bogus/>\n"))
    validator.validate_schema(xml, parse(xml))
    errors = validator.errors["bad.xml"]
    assert errors
    assert all(isinstance(e.line_number, int) and e.line_number > 0 for e in errors)
    assert any("Bogus" in e.message for e in errors)


def test_validate_schema_no_schema_found(tree, validator, parse):
    xml = write(tree[0], "x.xml", make_sample(schema_location="../XSD/Nope.xsd"))
    validator.validate_schema(xml, parse(xml))
    assert [e.message for e in validator.errors["x.xml"]] == [
        "No corresponding schema file found"
    ]
    assert validator.errors["x.xml"][0].line_number == 1


def test_validate_schema_unparseable_xsd_is_reported_as_generic_error(
    tree, validator, parse
):
    samples, schemas, _ = tree
    (schemas / "Test.xsd").write_text("this is not xml")
    xml = write(samples, "x.xml", make_sample())
    validator.validate_schema(xml, parse(xml))
    assert validator.errors["x.xml"][0].line_number == 1


def test_validate_schema_invalid_schema_definition_is_reported(tree, validator, parse):
    samples, schemas, _ = tree
    (schemas / "Test.xsd").write_text(
        '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">'
        '<xs:element name="Root" type="MissingType"/></xs:schema>'
    )
    xml = write(samples, "x.xml", make_sample())
    validator.validate_schema(xml, parse(xml))
    assert validator.errors["x.xml"]


class _RaisingSchema:
    def __init__(self, exc):
        self.exc = exc

    def validate(self, _doc):
        raise self.exc


def test_validate_schema_extracts_line_number_from_exception_text(
    tree, validator, parse
):
    xml = write(tree[0], "x.xml", make_sample())
    schema_path = str((tree[1] / "Test.xsd").resolve())
    validator._schema_cache[schema_path] = _RaisingSchema(
        etree.DocumentInvalid("bad thing, line 17")
    )
    validator.validate_schema(xml, parse(xml))
    error = validator.errors["x.xml"][0]
    assert (error.line_number, error.message) == (17, "bad thing, line 17")


def test_validate_schema_defaults_line_number_to_zero_without_match(
    tree, validator, parse
):
    xml = write(tree[0], "x.xml", make_sample())
    schema_path = str((tree[1] / "Test.xsd").resolve())
    validator._schema_cache[schema_path] = _RaisingSchema(
        etree.XMLSchemaError("no position info")
    )
    validator.validate_schema(xml, parse(xml))
    assert validator.errors["x.xml"][0].line_number == 0


# --------------------------------------------------------------------------
# validate_descriptors / _validate_element_descriptors
# --------------------------------------------------------------------------


def test_validate_descriptors_accepts_valid_uri_in_text(tree, validator, parse):
    xml = write(tree[0], "x.xml", make_sample(f"<Item>{GOOD_URI}</Item>"))
    validator.validate_descriptors(xml, parse(xml))
    assert validator.errors == {}


def test_validate_descriptors_checks_text_tail_and_attributes(tree, validator, parse):
    body = (
        "<Item>uri://ed-fi.org/GradeDescriptor#Bad1</Item>"
        " uri://ed-fi.org/GradeDescriptor#Bad2 "
        '<Item attr="uri://ed-fi.org/GradeDescriptor#Bad3" empty="">plain</Item>\n'
    )
    xml = write(
        tree[0],
        "x.xml",
        make_sample(body, root_attrs='ref="uri://ed-fi.org/GradeDescriptor#Bad4"'),
    )
    validator.validate_descriptors(xml, parse(xml))
    messages = sorted(e.message for e in validator.errors["x.xml"])
    assert messages == [
        f"No matching code value Bad{i} for GradeDescriptor" for i in (1, 2, 3, 4)
    ]


def test_validate_descriptors_uses_child_line_numbers(tree, validator, parse):
    xml = write(
        tree[0],
        "x.xml",
        make_sample("\n\n<Item>uri://ed-fi.org/GradeDescriptor#Bad</Item>\n"),
    )
    validator.validate_descriptors(xml, parse(xml))
    assert validator.errors["x.xml"][0].line_number == 6


def test_validate_descriptors_reports_internal_failures(
    tree, validator, parse, monkeypatch
):
    xml = write(tree[0], "x.xml", make_sample())

    def explode(*_args):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(validator, "_validate_element_descriptors", explode)
    validator.validate_descriptors(xml, parse(xml))
    error = validator.errors["x.xml"][0]
    assert error.line_number == 1
    assert error.message == "Error parsing XML file for descriptor validation: kaboom"


def test_validate_text_ignores_text_without_descriptor_uris(validator, tmp_path):
    validator._validate_text_for_descriptors(
        "just words, no uri", tmp_path / "x.xml", 1
    )
    assert validator.errors == {}


def test_validate_text_strips_code_value_whitespace(validator, tmp_path):
    validator._validate_text_for_descriptors(f"{GOOD_URI}   ", tmp_path / "x.xml", 1)
    assert validator.errors == {}


# --------------------------------------------------------------------------
# _validate_descriptor_reference
# --------------------------------------------------------------------------


def _ref(
    validator,
    tmp_path,
    namespace="ed-fi.org",
    descriptor="GradeDescriptor",
    code="First",
):
    validator._validate_descriptor_reference(
        tmp_path / "x.xml", 7, namespace, descriptor, code
    )
    return [str(e) for e in validator.errors.get("x.xml", [])]


def test_reference_missing_descriptor_file(validator, tmp_path):
    assert _ref(validator, tmp_path, descriptor="NopeDescriptor") == [
        "x.xml\t7\tNo matching descriptor file for NopeDescriptor"
    ]


def test_reference_valid_then_cached(validator, tmp_path, monkeypatch):
    assert _ref(validator, tmp_path) == []
    assert "GradeDescriptor" in validator._descriptor_cache

    # Second lookup must be served from the cache without re-reading the file.
    monkeypatch.setattr(
        validator, "_load_descriptor_data", lambda *a: pytest.fail("reloaded")
    )
    assert _ref(validator, tmp_path) == []


def test_reference_unknown_code_value(validator, tmp_path):
    assert _ref(validator, tmp_path, code="Nope") == [
        "x.xml\t7\tNo matching code value Nope for GradeDescriptor"
    ]


def test_reference_wrong_namespace(validator, tmp_path):
    assert _ref(validator, tmp_path, namespace="other.org") == [
        "x.xml\t7\tNo matching code value First for GradeDescriptor"
    ]


def test_reference_descriptor_without_namespace_is_not_loaded(validator, tmp_path):
    assert len(_ref(validator, tmp_path, code="NoNamespace")) == 1


def test_reference_descriptor_only_in_samples_dir(tree, validator, tmp_path):
    samples, _, descriptors = tree
    (descriptors / "GradeDescriptor.xml").rename(samples / "GradeDescriptor.xml")
    assert _ref(validator, tmp_path) == []


def test_reference_descriptor_in_both_dirs_samples_file_wins(tree, validator, tmp_path):
    samples, _, _ = tree
    (samples / "GradeDescriptor.xml").write_text(
        "<Interchange><GradeDescriptor><CodeValue>Second</CodeValue>"
        "<Namespace>uri://ed-fi.org/GradeDescriptor</Namespace></GradeDescriptor></Interchange>"
    )
    # Current behaviour: the samples-dir file is loaded last and replaces the cache entry.
    assert _ref(validator, tmp_path, code="Second") == []
    assert len(_ref(validator, tmp_path, code="First")) == 1


# --------------------------------------------------------------------------
# _load_descriptor_data
# --------------------------------------------------------------------------


def test_load_descriptor_data_namespaced_file(tree, validator):
    validator._load_descriptor_data(tree[2] / "GradeDescriptor.xml", "GradeDescriptor")
    assert validator._descriptor_cache["GradeDescriptor"] == {
        ("First", "uri://ed-fi.org/GradeDescriptor")
    }


def test_load_descriptor_data_file_without_xml_namespace(tmp_path, validator):
    path = write(
        tmp_path,
        "GradeDescriptor.xml",
        "<Root><GradeDescriptor><Namespace>uri://n/GradeDescriptor</Namespace>"
        "<CodeValue>A</CodeValue></GradeDescriptor></Root>",
    )
    validator._load_descriptor_data(path, "GradeDescriptor")
    assert validator._descriptor_cache["GradeDescriptor"] == {
        ("A", "uri://n/GradeDescriptor")
    }


def test_load_descriptor_data_malformed_file_warns_and_caches_empty(
    tmp_path, validator, capsys
):
    path = write(tmp_path, "GradeDescriptor.xml", "<broken>")
    validator._load_descriptor_data(path, "GradeDescriptor")
    assert validator._descriptor_cache["GradeDescriptor"] == set()
    err = capsys.readouterr().err
    assert err.startswith("Warning: Error loading descriptor file")
    assert str(path) in err


# --------------------------------------------------------------------------
# validate_all
# --------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["Samples", "XSD", "Descriptors"])
def test_validate_all_missing_directory(tree, validator, missing, capsys):
    target = tree[0].parent / missing
    for child in target.iterdir():
        child.unlink()
    target.rmdir()
    assert validator.validate_all() is False
    err = capsys.readouterr().err
    assert err.startswith("Error:") and "does not exist" in err


def test_validate_all_no_xml_files_is_success_with_warning(validator, capsys):
    assert validator.validate_all() is True
    assert "Warning: No XML files found" in capsys.readouterr().err


def test_validate_all_success(tree, validator, warm_schema_cache, capsys):
    write(tree[0], "a.xml", make_sample(f"<Item>{GOOD_URI}</Item>"))
    write(tree[0], "b.xml", make_sample("<Item>plain</Item>"))
    assert validator.validate_all() is True
    out = capsys.readouterr().out
    assert "Validating 2 XML files..." in out
    assert "Completed 2/2 files..." in out
    assert validator.errors == {}


def test_validate_all_collects_schema_and_descriptor_errors(
    tree, validator, warm_schema_cache
):
    write(tree[0], "good.xml", make_sample())
    write(
        tree[0],
        "bad.xml",
        make_sample("<Bogus/><Item>uri://ed-fi.org/GradeDescriptor#Nope</Item>"),
    )
    assert validator.validate_all() is False
    assert set(validator.errors) == {"bad.xml"}
    messages = [e.message for e in validator.errors["bad.xml"]]
    assert any("Bogus" in m for m in messages)
    assert "No matching code value Nope for GradeDescriptor" in messages


def test_validate_all_reports_unparseable_file_as_processing_error(tree, validator):
    write(tree[0], "broken.xml", "<Root><unclosed></Root>")
    assert validator.validate_all() is False
    error = validator.errors["broken.xml"][0]
    assert error.line_number == 1
    assert error.message.startswith("Processing error:")


def test_validate_all_merges_into_existing_errors_for_same_file(tree, validator):
    write(tree[0], "bad.xml", make_sample("<Bogus/>"))
    validator.add_error(vx.ValidationError("bad.xml", 99, "pre-existing"))
    assert validator.validate_all() is False
    assert validator.errors["bad.xml"][0].message == "pre-existing"
    assert len(validator.errors["bad.xml"]) > 1


def test_validate_all_appends_processing_error_to_existing_errors(tree, validator):
    write(tree[0], "broken.xml", "<Root>")
    validator.add_error(vx.ValidationError("broken.xml", 99, "pre-existing"))
    assert validator.validate_all() is False
    assert [e.message for e in validator.errors["broken.xml"]][0] == "pre-existing"
    assert validator.errors["broken.xml"][1].message.startswith("Processing error:")


def test_validate_all_handles_validator_construction_failure(
    tree, validator, monkeypatch
):
    write(tree[0], "a.xml", make_sample())

    def boom(*_args):
        raise RuntimeError("cannot construct")

    monkeypatch.setattr(vx, "XMLValidator", boom)
    assert validator.validate_all() is False
    assert validator.errors["a.xml"][0].message == "Processing error: cannot construct"


def test_validate_all_reports_exceptions_escaping_a_worker(
    tree, validator, monkeypatch, capsys
):
    write(tree[0], "a.xml", make_sample())

    class FailingExecutor:
        def __init__(self, *_, **__):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def submit(self, _fn, *_args):
            future = concurrent.futures.Future()
            future.set_exception(RuntimeError("worker died"))
            return future

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", FailingExecutor)
    # The worker failure is only logged; success is determined by collected errors.
    assert validator.validate_all() is True
    assert "Error processing file: worker died" in capsys.readouterr().err


# --------------------------------------------------------------------------
# print_errors
# --------------------------------------------------------------------------


def test_print_errors_when_clean(validator, capsys):
    validator.print_errors()
    assert capsys.readouterr().out == "No validation errors found.\n"


def test_print_errors_sorted_by_file(validator, capsys):
    validator.add_error(vx.ValidationError("/z/Zed.xml", 2, "second"))
    validator.add_error(vx.ValidationError("/a/Alpha.xml", 1, "first"))
    validator.print_errors()
    out = capsys.readouterr().out
    assert out.index("Errors in Alpha.xml:") < out.index("Errors in Zed.xml:")
    assert "  Alpha.xml\t1\tfirst" in out and "  Zed.xml\t2\tsecond" in out


# --------------------------------------------------------------------------
# main(): argument parsing, path resolution, exit codes
# --------------------------------------------------------------------------


def run_main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["validate_xml.py", *args])
    with pytest.raises(SystemExit) as exc:
        vx.main()
    return exc.value.code


def test_main_exit_0_on_success(tree, monkeypatch, capsys):
    samples, schemas, descriptors = tree
    write(samples, "a.xml", make_sample(f"<Item>{GOOD_URI}</Item>"))
    code = run_main(
        monkeypatch,
        "--samples-dir",
        str(samples),
        "--schemas-dir",
        str(schemas),
        "--descriptors-dir",
        str(descriptors),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "No validation errors found." in out
    assert "Validation completed successfully!" in out


def test_main_exit_1_on_validation_errors(tree, monkeypatch, capsys):
    samples, schemas, descriptors = tree
    write(samples, "a.xml", make_sample("<Bogus/>"))
    code = run_main(
        monkeypatch,
        "--samples-dir",
        str(samples),
        "--schemas-dir",
        str(schemas),
        "--descriptors-dir",
        str(descriptors),
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "Errors in a.xml:" in out
    assert "Validation failed with 1 files containing errors." in out


def test_main_exit_1_when_directory_missing(tmp_path, monkeypatch, capsys):
    missing = str(tmp_path / "missing")
    code = run_main(
        monkeypatch,
        "--samples-dir",
        missing,
        "--schemas-dir",
        missing,
        "--descriptors-dir",
        missing,
    )
    assert code == 1
    assert "does not exist" in capsys.readouterr().err


def test_main_exit_2_on_unexpected_exception(monkeypatch, capsys):
    def boom(self):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(vx.XMLValidator, "validate_all", boom)
    assert run_main(monkeypatch) == 2
    assert "Error: unexpected" in capsys.readouterr().err


def test_main_exit_2_on_keyboard_interrupt(monkeypatch, capsys):
    def interrupt(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(vx.XMLValidator, "validate_all", interrupt)
    assert run_main(monkeypatch) == 2
    assert "Validation interrupted by user." in capsys.readouterr().err


def test_main_rejects_unknown_option(monkeypatch, capsys):
    assert run_main(monkeypatch, "--bogus") == 2  # argparse exits with 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_main_help_exits_zero(monkeypatch, capsys):
    assert run_main(monkeypatch, "--help") == 0
    out = capsys.readouterr().out
    assert (
        "--samples-dir" in out and "--schemas-dir" in out and "--descriptors-dir" in out
    )


class _FakeValidator:
    """Captures constructor arguments so path resolution can be asserted directly."""

    instances = []

    def __init__(self, samples, schemas, descriptors):
        self.args = (samples, schemas, descriptors)
        self.errors = {}
        _FakeValidator.instances.append(self)

    def validate_all(self):
        return True

    def print_errors(self):
        pass

    def clear_caches(self):
        pass


@pytest.fixture
def fake_validator(monkeypatch):
    _FakeValidator.instances = []
    monkeypatch.setattr(vx, "XMLValidator", _FakeValidator)
    return _FakeValidator


REPO_ROOT = SCRIPT.parent.parent.parent


def test_main_defaults_resolve_against_repo_root(monkeypatch, fake_validator):
    assert run_main(monkeypatch) == 0
    assert fake_validator.instances[0].args == (
        str(REPO_ROOT / "Samples/Sample XML"),
        str(REPO_ROOT / "Schemas/Bulk"),
        str(REPO_ROOT / "Descriptors"),
    )


def test_main_absolute_paths_are_used_unchanged(tmp_path, monkeypatch, fake_validator):
    a, b, c = (tmp_path / n for n in "abc")
    assert (
        run_main(
            monkeypatch,
            "--samples-dir",
            str(a),
            "--schemas-dir",
            str(b),
            "--descriptors-dir",
            str(c),
        )
        == 0
    )
    assert fake_validator.instances[0].args == (str(a), str(b), str(c))


def test_main_dot_dot_paths_resolve_from_cwd(tmp_path, monkeypatch, fake_validator):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    code = run_main(
        monkeypatch,
        "--samples-dir",
        "../s",
        "--schemas-dir",
        "../x/y",
        "--descriptors-dir",
        "../d",
    )
    assert code == 0
    assert fake_validator.instances[0].args == (
        str((tmp_path / "s").resolve()),
        str((tmp_path / "x" / "y").resolve()),
        str((tmp_path / "d").resolve()),
    )


# --------------------------------------------------------------------------
# Script entry point and real-fixture end-to-end checks
# --------------------------------------------------------------------------


def test_module_run_as_script_exits_with_validation_status(tree, monkeypatch, capsys):
    samples, schemas, descriptors = tree
    write(samples, "a.xml", make_sample())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "--samples-dir",
            str(samples),
            "--schemas-dir",
            str(schemas),
            "--descriptors-dir",
            str(descriptors),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exc.value.code == 0


def test_cli_end_to_end_against_repo_testing_fixtures():
    """Real subprocess run over eng/xml-validator/testing, which deliberately contains bad data."""
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--samples-dir",
            str(FIXTURES / "XML"),
            "--schemas-dir",
            str(FIXTURES / "XSD"),
            "--descriptors-dir",
            str(FIXTURES / "Descriptors"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "No matching descriptor file for INVALID" in result.stdout
    assert (
        "No matching code value INVALID for EducationOrganizationCategoryDescriptor"
        in result.stdout
    )
