"""Migration system public API (tracer slice — issue 140)."""


from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from .operations import Operation
    from .pipeline import SchemaPipeline


class Migration:
    """Base class for migration files.

    Subclasses set `name`, `operations`, and optionally override `atomic`,
    `dependencies`, `reverse_operations`, `replaces`.

    A migration with `replaces` (written by `squash`) stands for the named
    migrations: it runs where none of them is applied, is recorded in their
    place where all of them are, and their files are skipped while it exists.
    """

    name: ClassVar[str] = ""
    operations: ClassVar[list["Operation"]] = []
    reverse_operations: ClassVar[list["Operation"] | None] = None
    dependencies: ClassVar[list[str]] = []
    atomic: ClassVar[bool] = True
    replaces: ClassVar[list[str]] = []


__all__ = ["Migration", "SchemaPipeline"]
