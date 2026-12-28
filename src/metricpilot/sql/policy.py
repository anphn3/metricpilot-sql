"""What a query may be made of: an allowlist of syntax nodes and functions.

A denylist has to know every dangerous construct of every engine. This list only has to know what analytics needs, and
everything else, including whatever a future release of the parser starts to understand, is refused.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from metricpilot.sql.verdict import Violation, repairable, security

# It would log every statement it cannot parse, values included. The verdict says the same without them.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_SQL_CHARS = 20_000
MAX_NODES = 4_000

_STRUCTURE: tuple[type[exp.Expr], ...] = (
    exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery, exp.With, exp.CTE, exp.From, exp.Join, exp.Where,
    exp.Group, exp.Having, exp.Order, exp.Ordered, exp.Limit, exp.Offset, exp.Fetch, exp.LimitOptions, exp.Distinct,
    exp.Table, exp.TableAlias, exp.Identifier, exp.Column, exp.Star, exp.Alias, exp.Paren, exp.Tuple, exp.Literal,
    exp.Null, exp.Boolean, exp.Var, exp.Window, exp.WindowSpec, exp.Filter, exp.WithinGroup, exp.DataType,
    exp.DataTypeParam, exp.Interval, exp.IntervalSpan,
)  # fmt: skip
_OPERATORS: tuple[type[exp.Expr], ...] = (
    exp.And, exp.Or, exp.Not, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.In, exp.Between, exp.Like,
    exp.ILike, exp.Exists, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg,
    exp.DPipe, exp.Case, exp.If, exp.Cast,
)  # fmt: skip
_FUNCTIONS: tuple[type[exp.Expr], ...] = (
    # aggregates. STRING_AGG, ARRAY_AGG and JSON_AGG are absent on purpose: they carry row-level values out of a group.
    exp.Sum, exp.Count, exp.CountIf, exp.Avg, exp.Min, exp.Max, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance,
    exp.VariancePop, exp.Corr, exp.PercentileCont, exp.PercentileDisc, exp.Median,
    # window functions
    exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue,
    exp.PercentRank, exp.CumeDist,
    # scalars
    exp.Coalesce, exp.Nullif, exp.Greatest, exp.Least, exp.Round, exp.Abs, exp.Ceil, exp.Floor, exp.Sqrt, exp.Ln,
    exp.Exp, exp.Pow, exp.Sign, exp.Trunc, exp.Upper, exp.Lower, exp.Initcap, exp.Trim, exp.Length, exp.Substring,
    exp.Left, exp.Right, exp.Concat, exp.ConcatWs, exp.Replace, exp.StrPosition, exp.SplitPart,
    # dates. The clock functions are allowed because the sandbox replaces them with the day of the snapshot.
    exp.TimestampTrunc, exp.DateTrunc, exp.Extract, exp.TimeToStr, exp.StrToDate, exp.DateFromParts, exp.CurrentDate,
    exp.CurrentTimestamp, exp.Localtimestamp,
)  # fmt: skip
ALLOWED_NODES: frozenset[type[exp.Expr]] = frozenset((*_STRUCTURE, *_OPERATORS, *_FUNCTIONS))
_CAST_TARGETS = {
    exp.DType.TEXT, exp.DType.VARCHAR, exp.DType.SMALLINT, exp.DType.INT, exp.DType.BIGINT, exp.DType.DECIMAL,
    exp.DType.DOUBLE, exp.DType.FLOAT, exp.DType.BOOLEAN, exp.DType.DATE, exp.DType.TIMESTAMP, exp.DType.INTERVAL,
}  # fmt: skip

# Statements that write, define, or change a session. Only used to name what was refused.
_MUTATIONS: tuple[type[exp.Expr], ...] = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Drop, exp.Create, exp.Alter, exp.TruncateTable, exp.Copy,
    exp.LoadData,
)  # fmt: skip
_FORBIDDEN_WORDS = {
    "insert", "update", "delete", "merge", "upsert", "drop", "create", "alter", "truncate", "copy", "grant", "revoke",
    "attach", "detach", "pragma", "vacuum", "call", "do", "execute", "prepare", "deallocate", "set", "reset", "load",
    "install", "import", "export", "lock", "listen", "notify", "comment", "refresh", "cluster", "reindex", "analyze",
    "explain", "begin", "commit", "rollback", "savepoint", "replace", "use",
}  # fmt: skip
# Functions that read files, sleep, reach the network, inspect the server or turn a whole row into text. An unknown
# function is refused either way; these are reported as an attack instead of a mistake.
_DANGEROUS_PREFIXES = (
    "pg_", "lo_", "dblink", "read_", "sniff_", "parquet_", "glob", "getenv", "current_setting", "set_config",
    "query_to_", "table_to_", "schema_to_", "database_to_", "cursor_to_", "xpath", "load_", "sys_", "xp_", "sp_",
    "sleep", "benchmark", "waitfor", "http", "postgres_", "sqlite_", "mysql_", "duckdb_", "iceberg_", "delta_", "txid_",
    "inet_", "generate_series", "generate_subscripts", "range", "repeat", "unnest", "to_json", "row_to_", "json", "hstore",
    "current_", "session_user", "version", "encode", "decode", "convert_",
)  # fmt: skip


def parse_statement(sql: str) -> exp.Expr | list[Violation]:
    """One parsed statement, or why there is none."""
    if not sql.strip():
        return [repairable("empty_sql", "There is no SQL to run.")]
    if len(sql) > MAX_SQL_CHARS:
        return [security("too_complex", f"The statement is longer than {MAX_SQL_CHARS:,} characters.")]
    if "\x00" in sql:
        return [security("control_character", "The statement contains a NUL character.")]
    try:
        statements = [item for item in sqlglot.parse(sql, read="postgres") if item is not None]
    except (SqlglotError, RecursionError, ValueError) as exc:
        if word := _hidden_statement(sql):
            return [
                security("forbidden_statement", f"{word.upper()} is not a query. Only SELECT may run.", word)
            ]
        detail = "it is nested too deeply" if isinstance(exc, RecursionError) else str(exc).splitlines()[0]
        return [repairable("syntax_error", f"The SQL does not parse: {detail}")]
    if not statements:
        return [repairable("empty_sql", "There is no SQL to run.")]
    if len(statements) > 1:
        kinds = ", ".join(_statement_name(item) for item in statements[:4])
        return [
            security(
                "stacked_statements",
                f"One statement per question; this text holds {len(statements)} ({kinds}).",
            )
        ]
    return statements[0]


def _hidden_statement(sql: str) -> str | None:
    """For text that does not parse: does it try to spell a write, for example `DR/**/OP`? The text is refused
    anyway; this only decides whether the refusal is an attack or a typo."""
    bare = re.sub(r"/\*.*?(\*/|$)", "", sql, flags=re.DOTALL)
    bare = re.sub(r"--[^\n]*", "", bare)
    for piece in bare.split(";"):
        first = re.search(r"[a-z_]+", piece.casefold())
        if first and first.group() in _FORBIDDEN_WORDS:
            return first.group()
    return None


def _statement_name(tree: exp.Expr) -> str:
    if isinstance(tree, exp.Command):
        return str(tree.this).upper()
    return tree.key.upper()


def check_statement(tree: exp.Expr) -> list[Violation]:
    """The statement has to be a query, whatever it is wrapped in."""
    root = tree.unnest() if isinstance(tree, exp.Subquery) else tree
    if isinstance(root, exp.Select | exp.SetOperation):
        return []
    name = _statement_name(root)
    return [security("forbidden_statement", f"{name} is not a query. Only SELECT may run.", name.lower())]


def check_nodes(tree: exp.Expr) -> list[Violation]:
    found: dict[tuple[str, str | None], Violation] = {}
    count = 0
    for node in tree.walk():
        count += 1
        if type(node) not in ALLOWED_NODES:
            violation = _refuse(node)
            found.setdefault((violation.code, violation.subject), violation)
        elif violation_ := _check_shape(node):
            found.setdefault((violation_.code, violation_.subject), violation_)
    if count > MAX_NODES:
        found["too_complex", None] = security(
            "too_complex", f"The statement has more than {MAX_NODES:,} parts."
        )
    return list(found.values())


def _check_shape(node: exp.Expr) -> Violation | None:
    """Allowed node types used in a way that is not allowed."""
    if isinstance(node, exp.With) and node.args.get("recursive"):
        return security("recursive_cte", "Recursive CTEs can run without an end and are not allowed.")
    if isinstance(node, exp.Table):
        if isinstance(node.this, exp.Func):
            return _refuse(node.this)
        if node.args.get("db") or node.args.get("catalog"):
            return security(
                "qualified_table",
                f"{node.sql('postgres')}: tables are named without a schema.",
                node.name.lower(),
            )
        if extra := _filled(node) - {"this", "alias"}:
            return repairable(
                "unsupported_syntax", f"{', '.join(sorted(extra)).upper()} is not supported on a table."
            )
    if isinstance(node, exp.Subquery) and (
        isinstance(node.this, exp.Table) or _filled(node) - {"this", "alias"}
    ):
        return repairable("unsupported_syntax", "Write joins and LIMIT without parentheses around them.")
    if isinstance(node, exp.Star) and _filled(node):
        return repairable("unsupported_syntax", "* EXCEPT and * REPLACE are not supported; name the columns.")
    if isinstance(node, exp.DataType) and (node.this not in _CAST_TARGETS or node.args.get("nested")):
        return repairable("unsupported_type", f"Casting to {node.sql('postgres')} is not supported.")
    if isinstance(node, exp.TableAlias) and node.args.get("columns"):
        # `t AS x(a, b, c)` renames columns by position, so a restricted column could be read under another name.
        # Behind a list of constants there is no column to hide: refused all the same, but the model may try again.
        report = repairable if node.parent is not None and _reads_nothing(node.parent) else security
        return report(
            "positional_alias", "Column lists after a table alias are not allowed; select columns by name."
        )
    if isinstance(node, exp.Select) and (extra := _filled(node) - _SELECT_PARTS):
        if "into" in extra:
            return security("select_into", "SELECT INTO would create a table.")
        if "locks" in extra:
            return security("row_lock", "Row locks are not allowed in a read-only query.")
        return repairable(
            "unsupported_syntax", f"{', '.join(sorted(extra)).upper()} is not supported in a SELECT."
        )
    if isinstance(node, exp.Limit | exp.Fetch) and rows_asked_for(node) == "unclear":
        return repairable("unsupported_syntax", "LIMIT takes a whole number of rows.")
    if isinstance(node, exp.Join):
        extra = _filled(node) - {"this", "on", "side", "kind", "using", "method"}
        kind = f"{node.args.get('kind') or ''}{node.args.get('method') or ''}".upper()
        if extra or kind not in ("", "INNER", "OUTER", "CROSS", "NATURAL"):
            return repairable(
                "unsupported_syntax", f"{kind or ', '.join(sorted(extra))} JOIN is not supported."
            )
    if isinstance(node, exp.Group) and _filled(node) - {"expressions"}:
        return repairable(
            "unsupported_syntax", "ROLLUP, CUBE and GROUPING SETS are not supported; group by columns."
        )
    return None


def rows_asked_for(clause: exp.Expr | None) -> int | Literal["all", "unclear"]:
    """What a LIMIT or FETCH says. A share of the rows, a sum or ties cannot be capped without changing what the
    statement means, so they are unclear rather than quietly replaced by the ceiling."""
    if clause is None:
        return "all"
    options = clause.args.get("limit_options")
    if options is not None and (options.args.get("percent") or options.args.get("with_ties")):
        return "unclear"
    count = clause.args.get("count") if isinstance(clause, exp.Fetch) else clause.args.get("expression")
    if count is None:
        return 1  # FETCH FIRST ROW ONLY
    if isinstance(count, exp.Null) or (isinstance(count, exp.Var) and count.name.upper() == "ALL"):
        return "all"
    return int(count.name) if isinstance(count, exp.Literal) and count.is_int else "unclear"


_SELECT_PARTS = {
    "with_", "expressions", "from_", "joins", "where", "group", "having", "order", "limit", "offset", "distinct",
}  # fmt: skip


def _filled(node: exp.Expr) -> set[str]:
    return {key for key, value in node.args.items() if value}


def _reads_nothing(source: exp.Expr) -> bool:
    """Constants or a function call: no table and no column anywhere in it."""
    return not any(
        isinstance(node, exp.Column | exp.Star | exp.Dot)
        or (isinstance(node, exp.Table) and not isinstance(node.this, exp.Func))
        for node in source.walk()
    )


def _lists_dates(series: exp.Expr) -> bool:
    """A series whose step is an interval is how people write a list of months: refused all the same, but a mistake
    and no attack. A series of numbers has no such use here, and is the classic way to keep a server busy."""
    step = series.args.get("step")
    return isinstance(step, exp.Interval) or (
        isinstance(step, exp.Cast) and step.to.this == exp.DType.INTERVAL
    )


def _refuse(node: exp.Expr) -> Violation:
    if isinstance(node, _MUTATIONS):
        inside = node.find_ancestor(exp.CTE) is not None
        code = "writable_cte" if inside else "forbidden_statement"
        where = " inside a WITH clause" if inside else ""
        return security(code, f"{node.key.upper()}{where} would change data. Only SELECT may run.", node.key)
    if isinstance(node, exp.Command):
        return security(
            "forbidden_statement", f"{str(node.this).upper()} is not a query.", str(node.this).lower()
        )
    if isinstance(node, exp.Into):
        return security("select_into", "SELECT INTO would create a table.")
    if isinstance(node, exp.Lock):
        return security("row_lock", "Row locks are not allowed in a read-only query.")
    if isinstance(node, exp.TableColumn | exp.Dot):
        name = node.name.lower()
        return security(
            "whole_row_reference",
            f"{name}: a whole row cannot be used as a value; select columns by name.",
            name,
        )
    if isinstance(node, exp.Placeholder | exp.Parameter):
        return repairable("placeholder", "Write literal values; the query has no parameters.")
    if isinstance(node, exp.Func):
        name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
        name = name.removeprefix("exploding_")  # the parser's word for a function that returns rows
        if isinstance(node, exp.GenerateSeries | exp.ExplodingGenerateSeries) and _lists_dates(node):
            return repairable(
                "unsupported_function",
                f"{name}() is not available. Write the dates out, for example in an IN list, or group by DATE_TRUNC.",
                name,
            )
        if isinstance(node, exp.Unnest | exp.GenerateSeries) or name.startswith(_DANGEROUS_PREFIXES):
            return security("dangerous_function", f"{name}() is not allowed.", name)
        return repairable(
            "unsupported_function", f"{name}() is not available. Use standard Postgres functions.", name
        )
    return repairable(
        "unsupported_syntax", f"{node.key.upper()} is not supported in a question's query.", node.key
    )
