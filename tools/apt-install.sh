#!/usr/bin/env bash
#
# The apt-install composite action's script: publish the path of
# tools/apt-get.sh, then update and install APT_INSTALL_PACKAGES through
# it. The inputs arrive in the environment; see apt-install/action.yml.

set -euo pipefail

apt_get="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/apt-get.sh"

if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "apt-get=${apt_get}" >>"${GITHUB_OUTPUT}"
fi

# Checked before the packages, so that a bad value is refused even when
# there is nothing to install. An empty one is an expression that did not
# resolve, not a request for the default.
options=(-y -o Dpkg::Options::=--force-confold)
case "${APT_INSTALL_RECOMMENDS-true}" in
    true) ;;
    false) options+=(--no-install-recommends) ;;
    *)
        echo "::error::apt-install: install-recommends must be 'true' or 'false'" >&2
        exit 1
        ;;
esac

# Whitespace, newlines included, separates packages.
read -r -d '' -a packages <<<"${APT_INSTALL_PACKAGES:-}" || true
if [ "${#packages[@]}" -eq 0 ]; then
    echo 'No packages named, nothing to install.'
    exit 0
fi

# A name, with an optional :arch and =version or /release, or a path to a
# local .deb. Anything else is refused: a leading "-" would be an option,
# and a trailing one, even after the :arch, asks apt to remove the package.
name='[a-z0-9][a-z0-9+.-]*[a-z0-9+.](:([a-z0-9-]*[a-z0-9]))?([=/][A-Za-z0-9.+:~-]*[A-Za-z0-9.+~])?'
for package in "${packages[@]}"; do
    if ! [[ "${package}" =~ ^${name}$ || "${package}" =~ ^\.{0,2}/.*\.deb$ ]]; then
        printf '::error::apt-install: %q is not a package name or a path to a .deb\n' "${package}" >&2
        exit 1
    fi
done

"${apt_get}" update
"${apt_get}" install "${options[@]}" -- "${packages[@]}"
