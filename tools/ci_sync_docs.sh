#!/bin/bash

cd ${GITHUB_WORKSPACE}

echo "Current state of ${GITHUB_WORKSPACE} workspace:"
ls -lrt
echo

cd shakenfist

datestamp=$(date "+%Y%m%d")
git checkout develop
git pull
git checkout -b sync-docs
git rebase develop

# Path to the sync script (in the actions repository)
SYNC_SCRIPT="${GITHUB_WORKSPACE}/actions/tools/sync_component_docs.py"
cp ${GITHUB_WORKSPACE}/shakenfist/mkdocs.yml.tmpl ${GITHUB_WORKSPACE}/mkdocs.yml

# Sync external docs and generate mkdocs.yml from template. Note that these
# are in the order they appear in the components nav bar, and that their
# component names might have been overridden by a component.yml file in
# the target repo's docs directory.
for external in \
        cloudgood \
        clingwrap \
        development \
        agent-python \
        andris \
        hunkydory \
        instar \
        kerbside \
        occystrap \
        ryll; do
    python3 "${SYNC_SCRIPT}" "${external}" \
        "${GITHUB_WORKSPACE}/${external}/docs" \
        "${GITHUB_WORKSPACE}/shakenfist/docs/components/${external}" \
        --template ${GITHUB_WORKSPACE}/mkdocs.yml \
        --output ${GITHUB_WORKSPACE}/mkdocs.yml.new
    mv ${GITHUB_WORKSPACE}/mkdocs.yml.new ${GITHUB_WORKSPACE}/mkdocs.yml
    git add docs/components/${external}
done

# Every placeholder in the template must have been substituted by the loop
# above. One left over means the template names a component this script does
# not sync -- the two repositories were changed out of order -- and committing
# it would publish an mkdocs.yml which is not valid YAML, taking the whole
# site down rather than just omitting a section. Stop instead, with the
# unsubstituted names in the log.
leftover=$(grep -o '%%[^%]*%%' ${GITHUB_WORKSPACE}/mkdocs.yml || true)
if [ -n "${leftover}" ]; then
    echo "Unsubstituted mkdocs.yml placeholders:"
    echo "${leftover}"
    echo
    echo "Each names a component in shakenfist's mkdocs.yml.tmpl which this"
    echo "script does not sync. Add it to the loop above, and to the checkout"
    echo "steps in shakenfist's sync-external-docs.yml, or remove it from the"
    echo "template. Nothing has been committed."
    exit 1
fi

mv ${GITHUB_WORKSPACE}/mkdocs.yml ${GITHUB_WORKSPACE}/shakenfist/mkdocs.yml

# Did we change anything?
echo
echo "Check if we changed anything..."
git status
echo

# Did we find something new?
if [ $(git status | grep -c modified || true) -gt 0 ]; then
    echo "Change detected..."
    echo

    git config --global user.name "shakenfist-bot"
    git config --global user.email "bot@shakenfist.com"
    git commit -a -m "Automated documentation sync for ${datestamp}."
    git push -f origin sync-docs
    echo
    gh pr create \
        --assignee mikalstill \
        --reviewer mikalstill \
        --title "Automated documentation sync for ${datestamp}." \
        --body "Automated documentation sync."
    echo
    echo "Pull request created."
fi
