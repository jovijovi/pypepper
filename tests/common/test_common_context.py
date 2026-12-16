import pytest

from pypepper.common.context import context
from pypepper.common.utils.uuid import new_uuid_32bits
from pypepper.exceptions import InternalException


def test_new_context():
    # New context by default
    ctx1 = context.new()
    ctx1.context["key1"] = "value1"
    value1 = ctx1.context.get("key1")
    print(f"Context({ctx1.context_id}) key1 -> {value1}")
    assert value1 == "value1"

    # New context by id
    ctx2 = context.new(context_id="42")
    ctx2.context["key2"] = "value2"
    value2 = ctx2.context.get("key2")
    print(f"Context({ctx2.context_id}) key2 -> {value2}")
    assert value2 == "value2"

    # New child context
    ctx3 = context.new(parent=ctx2, context_id="43")
    ctx3.with_value("key3", "value3")
    value3 = ctx3.context.get("key3")
    print(f"Context({ctx3.context_id}) key3 -> {value3}")
    parent_value2 = ctx3.parent.context.get("key2")
    print(f"Context({ctx3.context_id})'s parent({ctx3.parent.context_id}) key2 -> {parent_value2}")
    assert value3 == "value3"
    assert parent_value2 == "value2"


def test_born_chain():
    # Born 1st generation
    ctx5 = context.born(
        length=5,
        id_provider=new_uuid_32bits,
    )

    for i in range(5):
        context_id = ctx5.trace(i).context_id
        print(f"index={i}, context_id={context_id}")

    chain_head = ctx5.head()
    print("Chain head=", ctx5.head().context_id)
    print("Chain tail=", ctx5.context_id)

    # Born 2nd generation
    ctx10 = context.born(
        length=10,
        parent=ctx5,
    )

    for i in range(5):
        i += 5
        context_id = ctx10.trace(i).context_id
        print(f"index={i}, context_id={context_id}")

    print("Chain head=", ctx10.trace(0).context_id)
    print("Chain tail=", ctx10.context_id)
    assert chain_head.context_id == ctx10.head().context_id

    # Born the next one
    ctx11 = context.born(
        length=ctx10.length() + 1,
        parent=ctx10,
    )

    for i in range(1):
        i += 10
        context_id = ctx11.trace(i).context_id
        print(f"index={i}, context_id={context_id}")

    print("Chain head=", ctx11.head().context_id)
    print("Chain tail=", ctx11.context_id)
    assert chain_head.context_id == ctx11.head().context_id

    # A new chain fork
    ctx12 = context.born(
        length=ctx10.length() + 1,
        parent=ctx10,
    )
    print(f"index={10}, context_id={ctx12.trace(10).context_id}")
    print("Chain head=", ctx12.head().context_id)
    print("Chain tail=", ctx12.context_id)
    assert chain_head.context_id == ctx12.head().context_id


def test_get_chain_head():
    ctx = context.born(
        length=5,
    )
    head = ctx.head()
    assert ctx.length() == 5
    assert head is not ctx
    assert head.parent is None
    assert ctx.trace(0).context_id == head.context_id


def test_trace_raises_for_missing_index():
    root = context.new(context_id="root")
    child = context.new(parent=root, context_id="child")

    with pytest.raises(InternalException, match="context index not found"):
        root.trace(1)

    with pytest.raises(InternalException, match="context index not found"):
        child.trace(99)

    with pytest.raises(InternalException, match="context index not found"):
        child.trace(-1)


def test_born_rejects_non_positive_length():
    with pytest.raises(ValueError, match="length must be >= 1"):
        context.born(length=0)
    with pytest.raises(ValueError, match="length must be >= 1"):
        context.born(length=-1)


def test_born_parent_index_guard_and_iterative_depth():
    chain5 = context.born(length=5)
    # parent already at length - 1 returns itself cleanly
    assert context.born(length=5, parent=chain5) is chain5
    # parent exceeding target length fails fast instead of recursing infinitely
    with pytest.raises(ValueError, match="exceeds target length"):
        context.born(length=3, parent=chain5)

    # Exceeds default recursion limit (~1000) cleanly with iterative born() & trace()
    deep = context.born(length=1500)
    assert deep.length() == 1500
    assert deep.head().index == 0
    assert deep.trace(750).index == 750
    assert deep.trace(1499) is deep

    broken = context.new(context_id="broken")
    broken.index = 2
    with pytest.raises(InternalException, match="context index not found"):
        broken.trace(0)


if __name__ == "__main__":
    pytest.main()
