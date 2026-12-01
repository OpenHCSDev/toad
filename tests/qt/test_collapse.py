"""Collapsing a message, in the real Qt client on a real bus."""

from support.qt_client import walk

SECTION = """## Section {0}

This paragraph names what was done for part {0} and why it matters to the reader. {1}

- first item of {0}
- second item of {0} with `code`

```python
def part_{0}(x):
    return x * {0}
```
"""


def test_collapsing_a_long_message_from_its_end_never_empties_the_window(workspace):
    """Tristan, 2026-11-30: "on first collapse itself slow then after its fast". Collapsed, only
    the first part draws; it lay above the drawn rows, and the window stayed empty until the rows
    that then fill it were prepared."""
    workspace.thread("sender", "team")
    workspace.thread("reader", "team")
    body = "\n".join(SECTION.format(part, "It goes on for a while. " * 6) for part in range(24))
    for number in range(4):
        workspace.comms.messaging.send("sender", "reader", f"Report {number}\n\n{body}")
    walk(workspace, "collapse")
