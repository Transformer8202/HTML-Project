NUGE / NEON DEVELOPMENT GUIDELINES
===================================

Purpose
-------
These rules apply to future AI-assisted work on NUGE Collection Tool and related
projects. The goal is working software, not impressive-looking plans or claims.

Roles
-----
- ChatGPT/planner: inspect the current state, research uncertain APIs/standards,
  define a bounded task, acceptance criteria, risks, and verification steps.
- Neon/implementer: implement the assigned scope, run the relevant tests/build,
  inspect its own changes, and report exact evidence and remaining limitations.
- Independent reviewer: inspect behavior, architecture, edge cases, security,
  regressions, and test quality rather than trusting the implementation report.

Required workflow
-----------------
1. Inspect before changing. Read the current project instructions, relevant
   modules, tests, build scripts, and recent changes. Do not assume that an old
   plan or issue description still matches the repository.
2. Research first where correctness depends on external facts, APIs, file
   formats, platform versions, or compatibility. Prefer official documentation
   and record the source/version checked.
3. Define a bounded implementation task. State what is in scope, what is not,
   acceptance criteria, affected files, data-preservation requirements, and
   failure behavior before editing.
4. Prove risky behavior with a small test or fixture before broad implementation.
   Use synthetic fixtures for destructive, network, archive, or format tests.
5. Implement the smallest coherent change that satisfies the criteria. Preserve
   existing user data and stable interfaces. Do not add dependencies, services,
   UI frameworks, or subscriptions without approval.
6. Add regression tests for the bug and adjacent failure modes. Include malformed
   inputs, boundary values, duplicates, interrupted operations, and negative cases
   wherever relevant.
7. Run compilation, the focused tests, and the complete regression suite. Run the
   actual build/launcher when the environment permits. Never claim a test passed
   unless its output was observed.
8. Review the diff independently. Look for accidental data changes, unsafe paths,
   secrets in logs, unbounded memory/disk/network use, race conditions, incorrect
   success reporting, and tests that merely restate implementation assumptions.
9. Make at most one focused correction pass after review, then rerun every affected
   test and the complete suite.
10. Report changed files, behavior changes, exact test counts/results, commands
    and commit/PR references, live tests not performed, and known limitations.

Quality rules
-------------
- Prefer correctness, continuity, maintainability, and demonstrated behavior over
  feature count or cosmetic complexity.
- Keep tasks and prompts concise; reference this file and existing project docs
  instead of pasting the entire project history into every prompt.
- Do not silently replace user config, saved sources, wishlist entries, discovery
  history, library files, or original game/patch files.
- Treat remote page contents, filenames, archive metadata, and AI output as
  untrusted input. Validate all important decisions in local code.
- Do not treat HTTP 200, a matching filename, an extension, or a successful unzip
  as proof that a file is a valid game image.
- Fail closed on malformed, ambiguous, unsupported, or unsafe input. Explain what
  was rejected and preserve evidence in a local report.
- Never hide incomplete scans, untested integrations, skipped pages, or limits
  behind a success message.
- Keep standard-library-only operation as the default for this lightweight tool.
- Do not add API calls, paid model usage, cloud services, or credentials to the
  default workflow. Any optional paid integration must be explicitly enabled.
- For visual projects, validate the real rendered result in action; a design
  description or source-code screenshot is not proof of visual quality.

Completion standard
-------------------
A task is complete only when acceptance criteria are met, regression tests pass,
the changed code has been reviewed, and unverified behavior is clearly identified.
