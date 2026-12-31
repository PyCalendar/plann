# Contributing to plann

Contributions are mostly welcome.  If the length of this text scares you, then I'd rather want you to skip reading and just produce a pull-request in GitHub (though, if you're using AI-tools, then please have the AI read through all of this document).  If you find it too difficult to write test code, etc, then you may skip it and hope the maintainer will fix it.

## Moratorium on AI-generated pull requests

The [pycal.org AI policy](https://pycal.org/ai-policy/) also applies to plann.  Since this was not announced here, it will effectively apply to plann from 2027-01-01.  This implies a moratorium on AI-generated pull requests.  I will reevaluate the policy in a few months.

**One exception:** For plann, an AI-generated pull request is acceptable if you're struck by some significant bug and the pull request demonstrably solves the issue for you.  Keep in mind that it's **not acceptable** to pick some "low hanging fruit" on the issue tracker and generate a pull request for it - I can do the same myself.

It's fair to utilize the AI for code reviews and design reviews, but please include information about it.

## What to include

Every submission should ideally include:

- **Test code** covering the new behaviour or bug fix
- **Documentation** updates where relevant
- **A changelog entry** in `CHANGELOG.md` under `[Unreleased]`

## Development setup

```
make dev
```

This installs plann in editable mode with all dev dependencies.

## Running tests and linting

```
make test
make lint
```

## Commit messages

Please follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) and write messages in the imperative mood:

- `fix: correct time-range search handling for recurring events`
- `feat: add journal entry support`
- `docs: update README`

Rather than:

- `This commit fixes the time-range search`
- `Added journal support`

Note: older commits in this repository predate this convention and do not follow it.
