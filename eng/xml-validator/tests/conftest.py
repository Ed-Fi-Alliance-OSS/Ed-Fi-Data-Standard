# SPDX-License-Identifier: Apache-2.0
# Licensed to the Ed-Fi Alliance under one or more agreements.
# The Ed-Fi Alliance licenses this file to you under the Apache License, Version 2.0.
# See the LICENSE and NOTICES files in the project root for more information.

"""Shared fixtures: a tiny, generated sample/schema/descriptor tree under tmp_path."""

from pathlib import Path

import pytest
from lxml import etree

import validate_xml as vx

NS = "http://test"

MAIN_XSD = f"""<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns="{NS}"
    targetNamespace="{NS}" elementFormDefault="qualified">
  <xs:include schemaLocation="Types.xsd"/>
  <xs:element name="Root">
    <xs:complexType>
      <xs:sequence>
        <xs:element name="Item" type="ItemType" minOccurs="0" maxOccurs="unbounded"/>
      </xs:sequence>
      <xs:attribute name="ref" type="xs:string"/>
    </xs:complexType>
  </xs:element>
</xs:schema>
"""

# Lives in a separate file so tests prove includes resolve relative to the schemas dir.
TYPES_XSD = f"""<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns="{NS}"
    targetNamespace="{NS}" elementFormDefault="qualified">
  <xs:simpleType name="ItemType">
    <xs:restriction base="xs:string"/>
  </xs:simpleType>
</xs:schema>
"""

DESCRIPTOR_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Interchange xmlns="http://test">
  <GradeDescriptor>
    <CodeValue>First</CodeValue>
    <Description>ignored child</Description>
    <Namespace>uri://ed-fi.org/GradeDescriptor</Namespace>
  </GradeDescriptor>
  <GradeDescriptor>
    <CodeValue>NoNamespace</CodeValue>
  </GradeDescriptor>
</Interchange>
"""


def make_sample(
    body: str = "", root_attrs: str = "", schema_location: str = "../XSD/Test.xsd"
) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Root xmlns="{NS}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
        f'    xsi:schemaLocation="{NS} {schema_location}" {root_attrs}>\n'
        f"{body}</Root>\n"
    )


@pytest.fixture
def tree(tmp_path: Path):
    """Layout: tmp_path/{Samples,XSD,Descriptors}. Returns (samples, schemas, descriptors)."""
    samples = tmp_path / "Samples"
    schemas = tmp_path / "XSD"
    descriptors = tmp_path / "Descriptors"
    for d in (samples, schemas, descriptors):
        d.mkdir()
    (schemas / "Test.xsd").write_text(MAIN_XSD)
    (schemas / "Types.xsd").write_text(TYPES_XSD)
    (descriptors / "GradeDescriptor.xml").write_text(DESCRIPTOR_XML)
    return samples, schemas, descriptors


@pytest.fixture
def validator(tree):
    samples, schemas, descriptors = tree
    return vx.XMLValidator(str(samples), str(schemas), str(descriptors))


@pytest.fixture
def parse():
    def _parse(path: Path):
        return etree.parse(str(path))

    return _parse


@pytest.fixture
def warm_schema_cache(tree, validator, parse):
    """Pre-compile the test schema so multi-file validate_all() runs never race on os.chdir().

    validate_xml.XMLValidator.validate_schema() changes the process-wide cwd while compiling a
    schema, so two worker threads compiling concurrently can break relative xs:include
    resolution. Warming the (shared) cache keeps the multi-file tests deterministic.
    """
    probe = tree[2] / "_warm.xml"
    probe.write_text(make_sample())
    validator.validate_schema(probe, parse(probe))
    assert validator.errors == {}
