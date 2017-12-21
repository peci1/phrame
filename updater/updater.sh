#!/usr/bin/env bash

if [ "$EUID" -ne 0 ]; then
    echo "Please run as root"
    exit
fi

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

version_before=$(cat "$DIR/version")
echo "Old version: $version_before"

"$DIR/updater-as-root.sh"
su -c "$DIR/updater-as-user.sh" pi
"$DIR/updater-as-root-after-user.sh"

version_after=$(cat "$DIR/version")
echo "New version: $version_after"

if (( "$version_before" < "$version_after" )); then
    echo "Updating from version $version_before to $version_after"
    for file in $DIR/update_scripts/*; do
        echo $file
        echo "$(basename \"$file\")"
        if (( "$(basename \"$file\")" > "$version_before" )); then
            "$file"
        fi
    done
fi