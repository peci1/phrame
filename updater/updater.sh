#!/usr/bin/env bash

if [ "$EUID" -ne 0 ]; then
    echo "Please run as root"
    exit
fi

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

"$DIR/updater-as-root.sh"
su -c "$DIR/updater-as-user.sh" pi
"$DIR/updater-as-root-after-user.sh"


