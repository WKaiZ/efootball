import os

ENV = "EFOOTBALL_WORKFLOW_REPORT"


def announce(title, lines):
    path = os.environ.get(ENV)
    if path and lines:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join([f"  {title}", *(f"    {line}" for line in lines)]) + "\n")
