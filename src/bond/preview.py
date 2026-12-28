"""A prepared version as a read-only workspace with one entry."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .backend import VersionContent
from .models import BondError, DocumentEntry, PreparedVersion, VersionId


@dataclass(frozen=True)
class PreviewBackend:
    version_id: VersionId
    output: PreparedVersion

    async def list_documents(self) -> list[DocumentEntry]:
        return [DocumentEntry(self.output.document_name or self.version_id, self.version_id, self.output.format)]

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        if self.version_id not in version_ids:
            return {}
        return {self.version_id: VersionContent(self.output.data, self.output.format)}

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {self.version_id: self.output.manifest} if self.version_id in version_ids else {}

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        raise BondError("A preview is read-only")
