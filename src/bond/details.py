"""Compatibility imports for inspection and workspace graph queries."""

from .inspection import claim_units as claim_units
from .inspection import covering_kinds as covering_kinds
from .inspection import describe_location as describe_location
from .inspection import excerpt as excerpt
from .inspection import get_version as get_version
from .inspection import held_by as held_by
from .inspection import json_doc as json_doc
from .inspection import list_document_names as list_document_names
from .inspection import locate_pointer as locate_pointer
from .inspection import locator_problem as locator_problem
from .inspection import owner as owner
from .inspection import pointer as pointer
from .inspection import readable as readable
from .inspection import refs as refs
from .inspection import versions as versions
from .workspace_queries import citation_counts as citation_counts
from .workspace_queries import citation_edges as citation_edges
from .workspace_queries import cited_elsewhere as cited_elsewhere
from .workspace_queries import citing as citing
from .workspace_queries import stored_citations as stored_citations
