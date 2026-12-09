# Security policy

## Reporting a vulnerability

Please report security vulnerabilities privately, through GitHub's
private vulnerability reporting:

<https://github.com/shakenfist/actions/security/advisories/new>

The same form is behind the **Report a vulnerability** button on the
repository's **Security** tab. Please do not report a vulnerability in
a public issue, pull request or discussion: those are visible to
everyone the moment they are posted.

A useful report says:

* which release, version or commit you found the problem in;
* what the problem is, and what an attacker could do with it;
* how to reproduce it, as precisely as you can;
* whether anyone else knows about it, and whether you intend to
  publish it yourself; and
* how you would like to be credited, if at all.

If you are not sure whether something is a security problem, report it
privately anyway. We would much rather close a private report than
find a vulnerability described in a public issue.

This policy covers the code in this repository. It does not cover
deployments of that code run by other people: a problem specific to
one of those belongs with whoever operates it.

## What happens next

Shaken Fist is a small project maintained by volunteers, so these are
best-effort commitments rather than guarantees. They are the ones we
work to:

* We will acknowledge your report within five business days.
* Within 14 days of the report we will tell you whether we consider it
  a vulnerability, and how severe we think it is.
* We will keep you informed while we work on a fix, and may ask you to
  help confirm that it works.
* We will develop the fix in private, then publish the fix, a release
  carrying it and a GitHub security advisory together. We request a
  CVE identifier through GitHub for each advisory we publish.
* We will credit you in the advisory, unless you ask us not to.

We follow coordinated disclosure, with a default embargo of 90 days
from the report. If a fix is ready sooner we will publish sooner. If a
fix needs longer, we will tell you before the 90 days are up and agree
a new date with you. If a vulnerability is being actively exploited,
or is already public, we may publish before the embargo ends, and will
tell you first.

If you have heard nothing after five business days, please open a
public issue saying that you have sent a private report and would like
someone to look at it. Say only that a report exists, not what it is
about.

Published advisories are listed at
<https://github.com/shakenfist/actions/security/advisories>.

<!-- per-repository section: begin -->
## Supported versions

This repository publishes no releases and carries no version tags.
Every consumer pins `@main`, so `main` is the only version there is to
support, and a merge here reaches every consumer's next CI run with no
staging step in between. A fix lands on `main` and is live.

## Scope

Everything published here runs inside another repository's CI job,
often on a self-hosted runner the whole fleet shares. A vulnerability
in this repository is therefore something that lets a pull request, or
the code it carries, reach past the job that is testing it. For
example:

* a composite action or reusable workflow interpolating untrusted
  input -- a pull request's title, branch name or diff -- into a shell
  command or a script, so the pull request chooses what runs;
* the automated reviewer's confinement failing, so a pull request's
  tree reaches the job's GitHub token, the runner's on-disk SSH key or
  another job's files on a shared runner. What that confinement is, and
  why it is drawn where it is, is in
  [ARCHITECTURE.md](https://github.com/shakenfist/actions/blob/main/ARCHITECTURE.md);
* a secret, token or key reaching a log, a job annotation or an
  uploaded artifact; and
* a reusable workflow here reading a secret its caller did not pass it
  by name, which is the failure
  [docs/consuming.md](https://github.com/shakenfist/actions/blob/main/docs/consuming.md)
  tells callers not to make possible with `secrets: inherit`.

These are not vulnerabilities in this repository:

* a consumer's own workflow handing these actions more authority than
  they ask for, including calling a reusable workflow with
  `secrets: inherit`;
* anything that needs write access to this repository, or root on a
  runner: the CI fleet trusts both, and a change here deploys itself
  on merge, which is a property of the design rather than a flaw in
  it; and
* a vulnerability in Shaken Fist itself, in a tool these actions
  install, or in the disposable test clusters they deploy, which are
  built to be thrown away rather than hardened. Report those to the
  project that owns the code --
  [Shaken Fist's own policy](https://github.com/shakenfist/shakenfist/security/policy)
  for Shaken Fist.
<!-- per-repository section: end -->
