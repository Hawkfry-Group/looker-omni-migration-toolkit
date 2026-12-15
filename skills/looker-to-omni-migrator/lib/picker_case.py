"""
Picker Case - Liquid `{% if %}` on a parameter to a SQL CASE

Looker's `{% if %}` adds or removes SQL text. Omni's templating cannot do
that, so most conditionals need a person. One form has an exact SQL
equivalent: every branch compares a parameter with a fixed value, and every
branch holds one complete expression that stands where a value stands.

```
{% if region_level._parameter_value == 'country' %} ${country}
{% elsif region_level._parameter_value == 'city' %} ${city}
{% endif %}
```

becomes

```
CASE
  WHEN {{ filters.stores.region_level.value }} = 'country' THEN ${country}
  WHEN {{ filters.stores.region_level.value }} = 'city' THEN ${city}
END
```

This module answers whether a block has that form. It looks at the SQL
around the block (`position_problem`) and at each branch (`branch_problem`),
and gives the reason when it does not. `liquid_translator` writes the CASE.

## What is refused

- A branch that is a piece of SQL and not a value: a clause, a list, an
  alias (with or without AS), `DISTINCT x`, `AND x = 1`, a column position of GROUP BY.
- A block that stands for a condition (after WHERE, ON, AND, WHEN...), a
  table, a function name or a date part. A CASE is valid SQL after WHERE, but
  the warehouse can no longer use the condition to skip partitions.
"""

import re
from typing import List, NamedTuple, Optional, Tuple


class Token(NamedTuple):
    kind: str  # word, ref, string, quoted, number, liquid, comment or op
    text: str
    start: int
    end: int

    @property
    def word(self) -> str:
        return self.text.upper() if self.kind == 'word' else ''


_TOKEN_RE = re.compile(
    r"(?P<liquid>\{%.*?%\}|\{\{.*?\}\})"
    r"|(?P<ref>\$\{[^}]*\})"
    r"|(?P<comment>--[^\n]*|/\*.*?\*/)"
    r"|(?P<string>'(?:[^'\\]|''|\\.)*')"
    r"|(?P<quoted>\"[^\"]*\"|`[^`]*`)"
    r"|(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<word>[A-Za-z_][\w$]*)"
    r"|(?P<op>::|<=|>=|<>|!=|\|\||\S)",
    re.DOTALL
)

_OPERATORS = {'=', '<', '>', '<=', '>=', '<>', '!=', '+', '-', '*', '/', '%', '||'}
# Words a value can follow
_BEFORE_VALUE = {'SELECT', 'DISTINCT', 'BY', 'THEN', 'ELSE', 'CASE', 'LIKE', 'ILIKE', 'BETWEEN'}
_BEFORE_CONDITION = {'WHERE', 'ON', 'AND', 'OR', 'NOT', 'HAVING', 'WHEN', 'QUALIFY'}
# What cannot follow a value (a word not listed is an alias or the next clause)
_NOT_AFTER_VALUE = {'OVER', 'FILTER', 'WITHIN', 'JOIN', 'INNER', 'LEFT', 'RIGHT', 'FULL', 'CROSS', 'ON', 'USING', 'SET'}
# Words that make a branch more, or less, than one expression
_NOT_IN_VALUE = {'SELECT', 'FROM', 'WHERE', 'GROUP', 'ORDER', 'PARTITION', 'BY', 'HAVING', 'QUALIFY', 'LIMIT', 'OFFSET',
                 'UNION', 'EXCEPT', 'INTERSECT', 'JOIN', 'INNER', 'CROSS', 'ON', 'USING', 'WITH', 'AS', 'ASC', 'DESC',
                 'NULLS', 'DISTINCT', 'WHEN', 'THEN', 'ELSE', 'END', 'SET', 'VALUES'}
_BINARY_WORDS = {'AND', 'OR', 'IN', 'IS', 'LIKE', 'ILIKE', 'BETWEEN'}
_DATE_FUNCTIONS = {'DATE_TRUNC', 'DATETIME_TRUNC', 'TIMESTAMP_TRUNC', 'TRUNC', 'DATE_PART', 'EXTRACT', 'DATEADD', 'DATEDIFF',
                   'DATE_ADD', 'DATE_SUB', 'DATE_DIFF', 'DATETIME_DIFF', 'TIMESTAMP_DIFF', 'TIMESTAMPADD', 'TIMESTAMPDIFF',
                   'LAST_DAY'}
_DATE_PARTS = {'MILLENNIUM', 'CENTURY', 'DECADE', 'YEAR', 'ISOYEAR', 'QUARTER', 'MONTH', 'WEEK', 'ISOWEEK', 'DAY', 'DOW',
               'DOY', 'DAYOFWEEK', 'DAYOFYEAR', 'HOUR', 'MINUTE', 'SECOND', 'MILLISECOND', 'MICROSECOND', 'EPOCH'}
# Operators written as words: a value follows them
_WORD_OPERATORS = _BINARY_WORDS | {'SIMILAR', 'TO', 'RLIKE', 'REGEXP', 'GLOB', 'ESCAPE', 'COLLATE', 'DIV', 'MOD', 'OVER'}
# Constants and the last word of a type name or of IS NULL
_CONSTANTS = {'NULL', 'TRUE', 'FALSE', 'UNKNOWN', 'ISNULL', 'NOTNULL'}
_TYPE_ENDS = {('DOUBLE', 'PRECISION'), ('CHARACTER', 'VARYING'), ('CHAR', 'VARYING'), ('BIT', 'VARYING'), ('TIME', 'ZONE')}
_TYPED_LITERALS = {'DATE', 'TIME', 'DATETIME', 'TIMESTAMP', 'INTERVAL'}
_SIMPLE_VALUE_RE = re.compile(r"\$\{[^}]*\}(?:\.\w+)?|\w+(?:\.\w+)*|'[^'\\]*'")


def tokenize(sql: str) -> List[Token]:
    return [Token(match.lastgroup, match.group(0), match.start(), match.end()) for match in _TOKEN_RE.finditer(sql)]


def is_simple_value(text: str) -> bool:
    """True when the expression needs no parentheses inside a CASE branch"""
    return bool(_SIMPLE_VALUE_RE.fullmatch(text.strip()))


def branch_problem(text: str) -> Optional[str]:
    """Why a branch is not one complete SQL expression; None when it is"""
    tokens = tokenize(text)
    if not tokens:
        return "a branch is empty"
    if any(token.kind == 'comment' for token in tokens):
        return "a branch holds a SQL comment"
    depth = cases = 0
    outside: List[Token] = []  # the tokens outside parentheses, and each closing one
    for index, token in enumerate(tokens):
        if token.text in ('(', '['):
            depth += 1
        elif token.text in (')', ']'):
            depth -= 1
            if not depth:
                outside.append(token)
            if depth < 0:
                return "a branch closes a parenthesis it does not open"
        elif depth:
            continue
        else:
            outside.append(token)
        if depth or token.text in (')', ']'):
            continue
        if token.word == 'CASE':
            cases += 1
        elif token.word == 'END' and cases:
            cases -= 1
        elif cases:
            continue
        elif token.text in (',', ';'):
            return f"a branch holds `{token.text}`, so it is more than one value"
        elif token.word in _NOT_IN_VALUE:
            return f"a branch holds `{token.text}`, so it is a piece of SQL and not a value"
    if depth or cases:
        return "a branch leaves a parenthesis or a CASE open"
    first, last = tokens[0], tokens[-1]
    if first.word in _BINARY_WORDS or first.text in _OPERATORS - {'+', '-'} or first.text in ('.', '::'):
        return f"a branch starts with `{first.text}`, so it is a piece of SQL and not a value"
    if last.word in _BINARY_WORDS | {'NOT'} or last.text in _OPERATORS or last.text in ('.', '::'):
        return f"a branch ends with `{last.text}`, so it is a piece of SQL and not a value"
    if len(outside) > 1 and _is_alias(outside):
        return f"a branch ends with `{last.text}` after a complete value, so it looks like an alias"
    return None


def _is_alias(tokens: List[Token]) -> bool:
    """
    True when the last token is a name right after a complete value
    (`SUM(x) total`, with no AS). `tokens` holds no token from inside
    parentheses: a pair is its closing one.
    """
    previous, last = tokens[-2], tokens[-1]
    if last.kind not in ('word', 'quoted') or last.word in _CONSTANTS | {'END'}:
        return False
    if previous.end == last.start and previous.kind != 'op':
        return False  # one literal in two tokens: 0xFF, r"^a"
    if (previous.word, last.word) in _TYPE_ENDS or _ends_interval(tokens):
        return False
    if previous.kind != 'word':
        return previous.kind in ('ref', 'string', 'quoted', 'number', 'liquid') or previous.text in (')', ']')
    # A column (`t.date`), a type (`x::date`) or a first word such as `mod`, whatever the word means elsewhere
    is_name = len(tokens) > 2 and tokens[-3].text in ('.', '::')
    if previous.word == 'NOT' or (previous.word in _TYPED_LITERALS and last.text.startswith('"')):
        return is_name
    is_operator = (previous.word in _WORD_OPERATORS
                   or (previous.word == 'ZONE' and len(tokens) > 3 and tokens[-3].word == 'TIME'))
    return is_name or len(tokens) == 2 or not is_operator


def _ends_interval(tokens: List[Token]) -> bool:
    """True when the last token is the unit of an interval: `INTERVAL 1 DAY`, `INTERVAL -t.n DAYS`"""
    if tokens[-1].word.rstrip('S') not in _DATE_PARTS:
        return False
    index = len(tokens) - 2
    while index > 0 and (tokens[index].text in ('.', ')', '*', '/') or tokens[index].kind != 'op'):
        is_call = tokens[index + 1].text == ')'  # DAYOFWEEK(d) is a function, not a unit
        if tokens[index].word in {'INTERVAL', 'END'} or (tokens[index].word in _DATE_PARTS and not is_call):
            break
        index -= 1
    if tokens[index].text in ('-', '+'):
        index -= 1
    return index >= 0 and index < len(tokens) - 2 and tokens[index].word == 'INTERVAL'


def comment_spans(sql: str) -> List[Tuple[int, int]]:
    """
    (start, end) of every SQL comment, `# ...` included. Not exact: `#` is an
    operator in some warehouses, and a dollar-quoted string can hold `--`.
    """
    line_end = [(token.start, (sql + '\n').index('\n', token.start)) for token in tokenize(sql) if token.text == '#']
    return line_end + [(token.start, token.end) for token in tokenize(sql) if token.kind == 'comment']


def position_problem(sql: str, start: int, end: int, branches: List[str]) -> Optional[str]:
    """
    Why the block `sql[start:end]` does not stand where a value stands; None
    when it does

    `branches` holds the SQL of each branch: a number is a value after
    SELECT, and a column position after GROUP BY.
    """
    tokens = [token for token in tokenize(sql) if token.kind != 'comment']
    before = [token for token in tokens if token.end <= start]
    after = next((token for token in tokens if token.start >= end), None)

    previous = before[-1] if before else None
    if previous is not None:
        if previous.word in _BEFORE_CONDITION:
            return (f"it stands for a condition (after `{previous.text}`). A CASE there would stop the warehouse from "
                    f"using the condition to skip data")
        if previous.word not in _BEFORE_VALUE and previous.text not in _OPERATORS | {'(', ','}:
            return f"it does not stand where a value stands (after `{previous.text}`)"
    if after is not None:
        if (after.kind in ('liquid', 'string', 'number', 'ref', 'quoted') or after.text in ('(', '.', '[')
                or after.word in _NOT_AFTER_VALUE or (after.kind == 'word' and after.start == end)):
            return f"it does not stand where a value stands (before `{after.text}`)"

    # The clause or the function call the block sits in
    depth = 0
    for index in range(len(before) - 1, -1, -1):
        token = before[index]
        if token.text == ')':
            depth += 1
        elif token.text == '(' and depth:
            depth -= 1
        elif token.text == '(':
            caller = before[index - 1] if index else None
            parts = {branch.strip().strip("'").upper() for branch in branches}
            if caller is not None and caller.word in _DATE_FUNCTIONS and parts & _DATE_PARTS:
                return f"it picks the date part of `{caller.text}`, which has to be fixed in the SQL"
            break
        elif not depth and token.word in ('SELECT', 'FROM', 'WHERE', 'HAVING'):
            break
        elif not depth and token.word == 'BY':
            clause = before[index - 1].word if index else ''
            if clause in ('GROUP', 'ORDER') and any(branch.strip().isdigit() for branch in branches):
                return f"it picks a column position of {clause} BY, and a CASE would be read as a constant"
            break
    return None
