"""One tree, two engines. The canonical dialect is Postgres; DuckDB has to give the same answer, rounding included."""

from __future__ import annotations

from typing import Any, Literal

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import MappingSchema

Dialect = Literal["duckdb", "postgres"]
CANONICAL: Dialect = "postgres"


def _annotate_sum(annotator: Any, node: Any) -> Any:
    """Postgres adds up bigint as numeric, so dividing such a sum keeps its decimals."""
    annotator._annotate_by_args(node, "this", promote=True)
    if node.this.is_type(exp.DType.BIGINT):
        annotator._set_type(node, exp.DType.DECIMAL)
    return node


def _annotate_sub(annotator: Any, node: Any) -> Any:
    """date - date is a whole number of days, so dividing it truncates."""
    annotator._annotate_binary(node)
    if node.this.is_type(exp.DType.DATE) and node.expression.is_type(exp.DType.DATE):
        annotator._set_type(node, exp.DType.INT)
    return node


_METADATA: dict[Any, Any] = {
    **Postgres.EXPRESSION_METADATA,
    exp.Sum: {"annotator": _annotate_sum},
    exp.Sub: {"annotator": _annotate_sub},
}


def render(
    tree: exp.Expr, dialect: Dialect, schema: MappingSchema | None = None, *, pretty: bool = False
) -> str:
    """SQL text of the tree. Types are inferred first: `count / count` truncates in Postgres and must do so in DuckDB.

    Comments are dropped. They came from the model and have no business in a statement we send to a database.
    """
    typed = tree.copy()
    if schema is not None:
        # sqlglot only looks up the type of a column that names its table, and the scans we write do not.
        bare = [
            (column, select.args["from_"].this.name)
            for select in typed.find_all(exp.Select)
            if select.args.get("from_") and isinstance(select.args["from_"].this, exp.Table)
            for column in select.find_all(exp.Column)
            if not column.table and column.parent_select is select
        ]
        for column, table in bare:
            column.set("table", exp.to_identifier(table))
        typed = annotate_types(typed, schema=schema, dialect=CANONICAL, expression_metadata=_METADATA)
        for column, _ in bare:
            column.set("table", None)
        for node in list(typed.find_all(exp.Round)):
            _round_numeric(node)
    return typed.sql(dialect=dialect, pretty=pretty, comments=False)


def _round_numeric(node: exp.Expr) -> None:
    """Postgres rounds to n places only for numeric; a percentile or a square root is double precision."""
    if node.args.get("decimals") is None or node.this.is_type(
        exp.DType.DECIMAL, exp.DType.INT, exp.DType.BIGINT
    ):
        return
    node.set("this", exp.cast(node.this.copy(), "numeric"))
