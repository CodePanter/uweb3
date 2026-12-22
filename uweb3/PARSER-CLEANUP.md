# uWeb3 templateparser and safestring cleanup

These are replacement modules based on the supplied sources, not a complete
uWeb3 distribution. The original two modules retain their names, public
classes and the two-space indentation style. No external runtime dependencies
are required for these modules.

## Install / review

Merge the two files at their existing locations in your checkout:

- `uweb3/templateparser.py`
- `uweb3/libs/safestring/__init__.py`

The archive does not include or overwrite the parent package initializers.
The three files under `tests/` include both supplied suites (with small test
corrections) and the additional regression suite. Adapt the test locations
to your repository if needed.

Run from the archive root or the checkout root:

    python3 -W error::SyntaxWarning -m unittest discover -s tests

## Verification

- CPython 3.12.16: 170 tests passed.
- CPython 3.13: 170 tests passed.
- CPython 3.13 with the legacy AST literal classes removed: 170 tests passed.
- 147 tests from the supplied suites, 23 additional regression tests.

The compatibility branch for Python <3.8 remains, but those interpreters
and an actual Python 3.14 interpreter were not available for execution.
The removed-class test is not a substitute for testing on Python 3.14.
The rest of the framework was not supplied, so its integration was not tested.

## Template parser

- Raw regex literals eliminate invalid escape warnings.
- Use `ast.Constant` on 3.8+, retain legacy literal nodes on older Python.
  Permit booleans and None, disallow bytes and ellipsis in normal expressions.
- Walk all call arguments and keyword values; reject indirect calls and argument
  unpacking. Explicitly suppress Python's implicit built-in namespace; copy
  the whitelist rather than mutating it during evaluation.
- Explicitly expose int, float, str, bool, tuple, dict as well as existing types
  and math functions. Allow is/is not, not in, and ordinary named keywords.
  These replace some formerly implicit access and expand the declared language.
- Preserve lazy tag locals and short-circuit evaluation. Custom whitelist
  changes are per-parser, apply to cached conditionals and work even when the
  parser has no cached files yet.
- Filter arguments retain literals and arithmetic; use the restricted evaluator
  rather than the former unrestricted argument eval. Names, calls and attribute
  access are rejected. Named and trailing-comma filter arguments remain invalid.
- Apply closure filters in loops, fix ifnotpresent, preserve the missing-loop-tag
  error, and correct empty parser truthiness and path containment checks.
- Private-looking indices starting and ending in underscores no longer silently
  disappear; they render as unresolved tags. Ordinary underscored mapping keys
  remain readable, but private attributes are refused unless ALLOWPRIVATE is
  explicitly enabled. The original test for disappearing private indices was
  deliberately changed.
- JIT callable signature is checked before invoking it; a TypeError raised inside
  the function is not treated as an argument mismatch and retried.
- Reloaded templates are parsed before replacing the cached contents and hashes
  are updated. Dictionary output still has the original limited structural scope;
  it is not a general tree serializer.
- HTML output uses the existing encoded representation of foreign safe strings,
  then HTML-escapes it. The HTML-specific trusted type and explicit raw output
  remain exempt. The default HTML filter is a composition operation.

## Safe strings

- Constructor respects unsafe=False. escape/unescape are class methods now;
  migrate custom subclasses that implement them as instance methods.
- join honors the delimiter; format preserves the safe-string subclass.
- HTMLsafestring supports the conventional __html__ protocol.
- Existing cross-type concatenation retains its decode-and-reencode behavior.
  New compose() preserves the current encoded representation, applying another
  outer encoding; convert() explicitly decodes then re-encodes.
- JSONsafestring.from_value() serializes complete JSON values. Existing JSON
  fragment concatenation remains for compatibility and is not guaranteed to
  yield valid JSON. The existing permissive JsonEncoder fallback remains; do
  not serialize arbitrary sensitive application objects through it.
- SQLSAFE's legacy constructor, escape, and unescape operations work again.
  SQL formatting and foreign concatenation are deprecated, not a defense
  against SQL injection. Use driver parameter binding instead. SQLSAFE.unescape
  now returns a plain str rather than marking decoded SQL as safe.
- Email address extraction accepts longer conventional ASCII TLDs and reports
  missing addresses explicitly. It is not a full RFC mailbox validator.
- URL normalization is not URL scheme/host validation or shell escaping.

Example of the distinction between contexts:

    query = URLqueryargumentsafestring('a & b', unsafe=True)
    HTMLsafestring.convert(query)   # 'a &amp; b'
    HTMLsafestring.compose(query)   # 'a+%26+b'

## Security boundaries

This is a hardened expression subset for developer-authored templates, NOT a
sandbox for untrusted template authors. There is no CPU/memory quota; trusted
registered functions, descriptors, object magic methods, explicit raw output,
and caller-supplied eval locals can have side effects. Keep template files and
their directories under trusted control. Do not supply arbitrary application
objects where they expose sensitive data. Use the actual interpreter-specific
encoding and validation required for the destination (HTML text vs URL-bearing
attribute vs JavaScript/CSS, JSON, etc.). HTMLsafestring(data) with no unsafe flag
continues to mean that the caller explicitly trusts the representation.

## Test corrections

The supplied SQL tests had misuse of assertRaises and an unreachable second
assertion; these were corrected so that both wrong-count cases are checked with
tuples. Invalid escape strings in the supplied test source were made explicit
without changing their expected values. The one private-index expectation was
changed to the safer unresolved-tag behavior described above.
