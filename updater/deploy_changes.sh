#!/usr/bin/env bash

if [ "$EUID" -ne 0 ]; then
    echo "Please run as root"
    exit
fi

pushd /home/pi/apps/phrame 1>/dev/null

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

version=$(cat $DIR/version)
new_version=$((version+1))
echo $new_version | su -c "tee $DIR/version" pi

if [[ $# -gt 0 ]]; then
    msg="$1"
else
    msg="Deploy version $new_version"
fi

function deploy {
    repo="$1"
    msg="$2"
    
    cd "$repo"
    git add -A
    git commit -m "$msg"
    git push origin master
}
export -f deploy

deploy /etc "$msg"
su -c "deploy /home/pi \"$msg\"" pi
su -c "deploy /home/pi/apps/phrame \"$msg\"" pi

popd 1>/dev/null