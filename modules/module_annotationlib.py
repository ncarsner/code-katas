"""
Reading type annotations safely now that Python evaluates them lazily (PEP 649/749).
Useful for anything that introspects annotations at runtime: dataclass-like decorators,
serializers, CLI/argument builders, dependency injection, ORMs, and documentation tools,
especially when annotations name classes that are defined later (forward references).

Requires Python 3.14+. Related katas: `module_typing.py` (`typing.get_type_hints`),
`module_dunder_future.py` (`from __future__` imports).

What changed in 3.14:
  - Annotations are no longer evaluated when a function or class is defined. The compiler
    stores an `__annotate__(format)` function instead, and evaluation happens on first access.
  - So `def f(x: Undefined)` no longer raises at definition time; it raises NameError only
    when someone asks for real VALUEs while `Undefined` still doesn't exist.

The three public formats of `annotationlib.get_annotations(obj, format=...)`:
  Format.VALUE       evaluate to real objects; raise NameError on an undefined name (default)
  Format.FORWARDREF  real objects where possible, `ForwardRef` placeholders where not
  Format.STRING      source-like strings, nothing evaluated

Why not read `obj.__annotations__` directly:
  - It is VALUE only: one undefined name raises NameError and you get nothing back.
  - It differs by object kind (functions, classes, modules, callables wrapped by decorators),
    and on classes it used to leak a base class's annotations into subclasses (3.9 and older).
  - `get_annotations` handles every kind, every format, and `from __future__ import annotations`.
"""

import sys

if sys.version_info < (3, 14):
    _MSG = f"module_annotationlib requires Python 3.14+ (running {sys.version.split()[0]})."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)

import annotationlib
import typing
from annotationlib import Format, ForwardRef, get_annotations
from typing import Any, Callable, Dict


def describe(obj: Any) -> Dict[str, Dict[str, str]]:
    """Return `obj`'s annotations in each public format, as reprs, without ever raising NameError.

    Args:
        obj: A function, class, or module.

    Returns:
        Mapping of format name to {annotation name: repr}; VALUE maps to an error message
        when a name is still undefined.
    """
    result: Dict[str, Dict[str, str]] = {}
    for fmt in (Format.VALUE, Format.FORWARDREF, Format.STRING):
        try:
            anns = get_annotations(obj, format=fmt)
            result[fmt.name] = {k: repr(v) for k, v in anns.items()}
        except NameError as e:
            result[fmt.name] = {"<error>": f"NameError: {e}"}
    return result


def resolve_forward_refs(obj: Any, namespace: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate the ForwardRefs left in `obj`'s annotations against an extra namespace.

    Top-level ForwardRefs are evaluated one by one, so names found in `namespace` resolve
    and the rest stay as ForwardRef instead of failing the whole mapping. Refs nested inside
    generics (e.g., `list[ForwardRef('X')]`) are left alone.

    Args:
        obj: Object to read annotations from.
        namespace: Names to make available during evaluation (e.g., classes defined later
            or in another module).

    Returns:
        Annotations with every resolvable ForwardRef replaced by its value.
    """
    resolved: Dict[str, Any] = {}
    for name, value in get_annotations(obj, format=Format.FORWARDREF).items():
        if isinstance(value, ForwardRef):
            try:
                value = value.evaluate(globals=namespace)
            except NameError:
                pass  # still undefined; keep the placeholder
        resolved[name] = value
    return resolved


def field_names_without_evaluating(namespace: Dict[str, Any]) -> Dict[str, str]:
    """Read annotations from a class body namespace before the class exists (metaclass use).

    In 3.14 the compiler stores the class body's annotate function under an
    implementation-defined key, so look it up with `get_annotate_from_class_namespace`
    and call it with `call_annotate_function`, which also supplies formats the generated
    function does not implement itself (calling `annotate(Format.STRING)` directly raises
    NotImplementedError).

    Args:
        namespace: The `ns` mapping a metaclass `__new__` receives.

    Returns:
        {field name: annotation as string}, or {} if the class body has no annotations.
    """
    annotate = annotationlib.get_annotate_from_class_namespace(namespace)
    if annotate is None:
        return {}
    return annotationlib.call_annotate_function(annotate, Format.STRING)


class FieldRecorder(type):
    """Metaclass that records annotated field names at class creation, never evaluating them."""

    def __new__(mcls, name: str, bases: tuple, ns: Dict[str, Any]) -> "FieldRecorder":
        cls = super().__new__(mcls, name, bases, ns)
        cls._fields = field_names_without_evaluating(ns)
        return cls


def _future_annotations_function() -> Callable[..., Any]:
    """Build a function in a module that uses `from __future__ import annotations`."""
    source = (
        "from __future__ import annotations\n"
        "def legacy(count: int, owner: NotYetDefined) -> str: ...\n"
    )
    namespace: Dict[str, Any] = {}
    exec(source, namespace)
    return namespace["legacy"]


# --- Demo subjects. Annotations name classes that do not exist yet. ---


def make_order(customer: Customer, items: list[Item], note: str = "") -> Order:  # noqa: F821
    """Defining this raises nothing in 3.14, even though none of the classes exist yet."""
    raise NotImplementedError


class Item:
    sku: str
    price: float
    supplier: Supplier  # noqa: F821  (never defined)


if __name__ == "__main__":
    print(f"Python {sys.version.split()[0]}\n")

    print("=== 1. Forward references: the three formats, before the classes exist ===")
    for fmt, anns in describe(make_order).items():
        print(f"  {fmt:<10} {anns}")
    try:
        make_order.__annotations__
    except NameError as e:
        print(f"  make_order.__annotations__ -> NameError: {e}  (VALUE only, all or nothing)")

    print("\n=== 2. Resolving ForwardRefs ===")
    anns = get_annotations(make_order, format=Format.FORWARDREF)
    ref = anns["customer"]
    print(f"  {ref!r}: type={type(ref).__name__}, __forward_arg__={ref.__forward_arg__!r}")

    class Customer:
        pass

    class Order:
        pass

    # Customer and Order are local to this block, so they are not in the function's globals.
    partial = resolve_forward_refs(make_order, {"Customer": Customer, "Order": Order})
    print(f"  with Customer, Order supplied -> {partial}")
    print("  list[Item] was already real: Item became a module global before the first lookup.")

    print("\n=== 3. Lazy evaluation: defining the missing name later fixes VALUE ===")
    print(f"  Item, before Supplier exists: {describe(Item)['VALUE']}")
    globals()["Supplier"] = type("Supplier", (), {})
    print(f"  Item, after Supplier exists:  {get_annotations(Item)}")

    print("\n=== 4. call_annotate_function and get_annotate_from_class_namespace ===")
    print(f"  make_order.__annotate__ is {make_order.__annotate__!r}")
    try:
        make_order.__annotate__(Format.STRING)
    except NotImplementedError:
        print("  make_order.__annotate__(Format.STRING) -> NotImplementedError (compiler-generated functions only do VALUE)")
    as_strings = annotationlib.call_annotate_function(make_order.__annotate__, Format.STRING)
    print(f"  call_annotate_function(..., STRING) -> {as_strings}")

    class Invoice(metaclass=FieldRecorder):
        number: int
        total: Money  # noqa: F821  (never defined; the metaclass must not evaluate it)
        lines: list[LineItem]  # noqa: F821

    print(f"  FieldRecorder captured Invoice._fields = {Invoice._fields}")

    print("\n=== 5. Formatting helpers ===")
    as_text = annotationlib.annotations_to_string({"x": list[int], "y": int | None})
    print(f"  annotations_to_string({{'x': list[int], 'y': int | None}}) -> {as_text}")
    print(f"  type_repr(dict[str, int]) -> {annotationlib.type_repr(dict[str, int])!r}")
    print(f"  type_repr(Item) -> {annotationlib.type_repr(Item)!r}")

    print("\n=== 6. Migration ===")
    legacy = _future_annotations_function()
    print("  a) `from __future__ import annotations` stores every annotation as a string, even for VALUE:")
    print(f"     get_annotations(legacy)               -> {get_annotations(legacy)}")
    try:
        get_annotations(legacy, eval_str=True)
    except NameError as e:
        print(f"     get_annotations(legacy, eval_str=True) -> NameError: {e}")
    print("     In 3.14 the import is unnecessary for forward references; deleting it turns the strings")
    print("     back into real objects. Code that parsed the strings itself should switch to Format.STRING.")

    print("  b) typing.get_type_hints still works, but it is VALUE only and all or nothing:")
    try:
        typing.get_type_hints(Invoice)
    except NameError as e:
        print(f"     get_type_hints(Invoice) -> NameError: {e}")
    print(f"     get_annotations(Invoice, format=FORWARDREF) -> {get_annotations(Invoice, format=Format.FORWARDREF)}")
    print("     It also differs: it turns a None annotation into NoneType, merges base classes, and strips")
    print("     Annotated[...] unless include_extras=True. Prefer get_annotations unless you need those.")

"""
Summary:
  - Call annotationlib.get_annotations(obj, format=...), not obj.__annotations__.
  - Use FORWARDREF in tooling that must not crash on names defined later; resolve with
    ForwardRef.evaluate(globals=..., owner=...) once the names exist.
  - Use STRING for display and documentation; nothing is evaluated, so it has no side effects.
  - Inside a metaclass, get_annotate_from_class_namespace + call_annotate_function read
    fields before the class (or the annotated types) exist.
"""
