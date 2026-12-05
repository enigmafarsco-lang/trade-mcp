#!/bin/sh
here=$(dirname "$0")
exec python3 "$here/scripts/fetch_tf.py" "$@"
