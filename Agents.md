## Goals

We want to build archives and wheels for Git. Our goals are:

**The builds are reproducible and auditable** We should be able to give some the
Dockerfile and the helper scripts, and they should be able to run it and get
identical output. That means they need to stay reproducible over time, and we
need to keep the number of ways they can fail due to changes over time minimal.
While we pin everything, we should avoid relying on the exact pins: Update a
build tool should ideally not change the output bytes. Updates that may change
the output should not break the build. This also means keeping the build
dependencies minimal: We intentionally build e.g. without Perl, to avoid the
massive surface that Perl is.

**The builds are highly compatible** We must support all the main Git commands,
but more importantly, they must have the same behavior as a regular Git you'd
get from `apt install git`. It's not acceptable that e.g. the regex engine or
the network stack support different character sets or use a different
implementation that fails where the baseline succeeds. We do remove some baggage
(e.g., CVS support).

**The builds are secure** As we statically link, we need to ship updates to Git
and all the linked dependencies, if there is a vulnerability that affects users.
On the other hand, there is a lot of CVE noise, and we need to be clear we're
not looking for "Zero open CVEs" and will only update and release for proven
vulnerabilities.

**The builds are portable** We want to be able to cover a wide range of our
users. We may also want to extend platform support over the 6 targets currently
build, and our setup should be flexible enough for that.

## Instructions

- Use `.joinpath()` instead of `/` for Python
- Prefer if-statements over ternary operators
- Document with a comment whenever you use a non-self-explanatory option
- Comments document intent, or non-obvious outcomes or connections
- Whenever you set an option, check if it is really required. Can we do it
  simpler without that option? Is the functionality implied?
- You are not allowed to change the Readme without explicit consent
- The packed archives may not start with a `.` directory
