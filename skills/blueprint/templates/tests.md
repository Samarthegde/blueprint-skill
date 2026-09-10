# How we will prove it works

Written before the code, so the tests check what was agreed and not what happened to be built.

Test command: <fill: the one command, in backticks, that runs the automated checks below from the project folder. If none can be automated, write None and the reason.>

Quality command: <fill: the one command, in backticks, that runs the project's linter and type checker from the project folder, such as `ruff check . && mypy .` or `npm run lint && npx tsc --noEmit`. If the project has none, write None and the reason.>

## AC1: <fill: the criterion in a few words>

- **Check:** <fill: the test to write, the command to run, or the steps to do by hand>
- **Expect:** <fill: the exact result that counts as a pass>
- **Who checks:** <fill: Automated, if the test command covers it, or By you, if only a person can check it, such as by looking in a browser>
- **Edge cases:** <fill: empty, invalid, repeated, very large, or something it depends on failing, and what should happen. "None" needs a reason.>
