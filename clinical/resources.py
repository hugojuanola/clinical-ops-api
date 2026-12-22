"""FHIR-inspired JSON representations and write contracts."""

from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    PastDate,
    StringConstraints,
)
from sqlalchemy import RowMapping, Table

from clinical import db

Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"),
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patient(Input):
    name: Label
    birth_date: PastDate = Field(alias="birthDate")


class EncounterChange(Input):
    status: Literal["planned", "in-progress", "finished"]
    start_time: AwareDatetime = Field(alias="start")


class Encounter(EncounterChange):
    patient_id: UUID = Field(alias="subject")


class Observation(Input):
    patient_id: UUID = Field(alias="subject")
    code: Label
    value: FiniteFloat = Field(alias="valueQuantity")
    unit: Label
    effective: AwareDatetime = Field(alias="effectiveDateTime")


@dataclass(frozen=True)
class Resource:
    path: str
    kind: str
    table: Table
    fields: dict[str, str]

    def render(self, row: RowMapping) -> dict[str, Any]:
        return {
            "resourceType": self.kind,
            "id": str(row["id"]),
            **{external: row[internal] for internal, external in self.fields.items()},
        }


PATIENT = Resource(
    "patients",
    "Patient",
    db.patients,
    {"name": "name", "birth_date": "birthDate", "version": "version"},
)
ENCOUNTER = Resource(
    "encounters",
    "Encounter",
    db.encounters,
    {"patient_id": "subject", "status": "status", "start_time": "start", "version": "version"},
)
OBSERVATION = Resource(
    "observations",
    "Observation",
    db.observations,
    {
        "patient_id": "subject",
        "code": "code",
        "value": "valueQuantity",
        "unit": "unit",
        "effective": "effectiveDateTime",
    },
)
DOCUMENT = Resource(
    "documents",
    "DocumentReference",
    db.documents,
    {"patient_id": "subject", "mime": "contentType", "size": "size", "checksum": "sha256"},
)
RELATED = (ENCOUNTER, OBSERVATION, DOCUMENT)
