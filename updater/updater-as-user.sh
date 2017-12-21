#!/usr/bin/env bash

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
source "$DIR/functions.sh"

# update /home/pi
update_repo /home/pi

# update /home/pi/apps/phrame
update_repo /home/pi/apps/phrame
