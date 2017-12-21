function update_repo {
    repo=$1
    cd "$repo"
    git fetch origin master
    if [ "$(git diff master origin/master | wc -l)" != "0" ]; then
        git stash
        git reset --hard origin/master
    fi
}