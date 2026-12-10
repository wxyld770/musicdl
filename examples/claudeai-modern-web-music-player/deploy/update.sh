#!/bin/bash
# Install root-owned as /usr/local/sbin/soundtrack-release.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root
unset CDPATH DOCKER_CONFIG DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH
umask 077
base=/var/lib/soundtrack-deploy
if [[ $# != 2 || ! $1 =~ ^[0-9a-f]{40}$ || ! $2 =~ ^[0-9a-f]{64}$ ]]; then
    echo 'Usage: soundtrack-release COMMIT_SHA ARCHIVE_SHA256' >&2
    exit 2
fi
sha=$1
digest=$2
tag="soundtrack:$sha"
production=soundtrack:production
cd "$base"
exec 9>release.lock
flock -x 9
docker() { /usr/bin/docker --host unix:///var/run/docker.sock "$@"; }
python=/usr/bin/python3
[[ -x $python ]] || python=/usr/libexec/platform-python

check_service() {
    local image=$1 attempt
    for ((attempt=0; attempt<20; attempt++)); do
        if [[ $(docker container inspect -f '{{.State.Running}} {{.Image}}' soundtrack 2>/dev/null) == "true $image" ]] &&
           curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:5082/api/sources 2>/dev/null |
               "$python" -I -c '
import json, sys
rows = json.load(sys.stdin)
sys.exit(0 if isinstance(rows, list) and rows and all(isinstance(r, dict)
    and all(isinstance(r.get(k), str) and r[k] for k in ("id", "label", "short"))
    and isinstance(r.get("default"), bool) for r in rows) else 1)' 2>/dev/null; then return 0; fi
        sleep 1
    done
    echo 'soundtrack container or /api/sources health check failed' >&2
    return 1
}

rollback() {
    local old
    old=$(<pending)
    if [[ $old == none ]]; then
        /usr/bin/systemctl stop soundtrack || return 1
        if [[ -n $(docker image ls -q "$production") ]]; then
            docker image rm "$production" || return 1
        fi
    elif [[ $old =~ ^sha256:[0-9a-f]{64}$ ]]; then
        docker image tag "$old" "$production" || return 1
        /usr/bin/systemctl restart soundtrack || return 1
        check_service "$old" || return 1
    else
        echo 'Invalid root-owned recovery journal' >&2
        return 1
    fi
    rm -- pending || return 1
    echo "Previous soundtrack release restored ($old)." >&2
}
if [[ -f pending ]]; then rollback; fi
work=$(mktemp -d "$base/release.XXXXXXXX")
cleanup() {
    local code=$?
    trap - EXIT
    trap '' HUP INT TERM
    if [[ -f pending ]] && ! rollback; then
        echo 'Recovery failed; retained the previous image ID in the release journal.' >&2
        code=1
    fi
    rm -rf -- "$work"
    exit "$code"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Copy from an opened regular file, then parse only the verified private copy.
# Docker receives a fresh, single-tag Docker archive. Auxiliary OCI indexes and
# legacy repository maps in the upload cannot add tags on the shared daemon.
"$python" -I - "$base/incoming/$sha.tar.gz" "$digest" "$tag" "$work" <<'PY'
import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
import tempfile

path, digest, tag, work = sys.argv[1:]
maximum = 8 * 1024 ** 3
fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, 'rb') as source, tempfile.TemporaryFile(dir=work) as archive:
    info = os.fstat(source.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
        sys.exit('Invalid uploaded archive')
    hasher = hashlib.sha256()
    copied = 0
    for block in iter(lambda: source.read(1024 * 1024), b''):
        copied += len(block)
        if copied > maximum:
            sys.exit('Uploaded archive is too large')
        hasher.update(block)
        archive.write(block)
    if hasher.hexdigest() != digest:
        sys.exit('Archive SHA-256 mismatch')
    archive.seek(0)
    blob = re.compile(r'(?:blobs/sha256/[0-9a-f]{64}|[0-9a-f]{64}\.json|[0-9a-f]{64}/layer\.tar)')
    manifest = None
    available = set()
    size = 0
    with tarfile.open(fileobj=archive, mode='r|gz') as incoming, tarfile.open(os.path.join(work, 'image.tar'), 'w') as out:
        for member in incoming:
            name = member.name
            if name.startswith('./'):
                name = name[2:]
            size += member.size
            if size > maximum or len(incoming.members) > 2048:
                sys.exit('Expanded image archive exceeds deployment limit')
            if name == 'manifest.json':
                if manifest is not None or not member.isfile() or member.size > 262144:
                    sys.exit('Invalid Docker image manifest')
                manifest = json.loads(incoming.extractfile(member).read().decode('utf-8'))
            elif blob.fullmatch(name):
                if not member.isfile() or name in available:
                    sys.exit('Invalid Docker image entry')
                entry = tarfile.TarInfo(name)
                entry.size = member.size
                out.addfile(entry, incoming.extractfile(member))
                available.add(name)
        if not isinstance(manifest, list) or len(manifest) != 1 or manifest[0].get('RepoTags') != [tag]:
            sys.exit('Only the requested single soundtrack image is accepted')
        config, layers = manifest[0]['Config'], manifest[0]['Layers']
        if config not in available or not isinstance(layers, list) or not layers or any(p not in available for p in layers):
            sys.exit('Incomplete Docker image')
        payload = json.dumps([{'Config': config, 'Layers': layers, 'RepoTags': [tag]}]).encode('utf-8')
        entry = tarfile.TarInfo('manifest.json')
        entry.size = len(payload)
        out.addfile(entry, io.BytesIO(payload))
PY
docker image load -i "$work/image.tar"
image=$(docker image inspect -f '{{.Id}}' "$tag")
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'Missing loaded image' >&2; exit 1; }

finish_release() {
    local count=0 commit expected actual
    rm -f -- "$base/incoming/$sha.tar.gz"
    {
        printf '%s %s\n' "$sha" "$image"
        if [[ -f releases ]]; then awk -v current="$sha" '$1 != current' releases; fi
    } > "$work/releases"
    mv -- "$work/releases" releases
    : > "$work/retained"
    while read -r commit expected; do
        [[ $commit =~ ^[0-9a-f]{40}$ && $expected =~ ^sha256:[0-9a-f]{64}$ ]] || continue
        ((count+=1))
        if (( count > 2 )); then
            actual=$(docker image ls --no-trunc -q "soundtrack:$commit")
            if [[ $actual != "$expected" ]]; then continue; fi
            if docker image rm --no-prune "soundtrack:$commit"; then continue; fi
            echo "Cleanup deferred for soundtrack:$commit" >&2
        fi
        printf '%s %s\n' "$commit" "$expected" >> "$work/retained"
    done < releases
    mv -- "$work/retained" releases
}

old=$(docker image ls --no-trunc -q "$production")
if [[ $old == "$image" ]] && check_service "$image"; then
    finish_release
    echo "Already serving $sha."
    exit 0
fi
[[ -z $old || $old =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'Unexpected current image ID' >&2; exit 1; }
printf '%s\n' "${old:-none}" > "$work/previous"
mv -- "$work/previous" pending
docker image tag "$image" "$production"
/usr/bin/systemctl restart soundtrack
check_service "$image"
rm -- pending
finish_release
echo "Deployed and verified $sha ($image)."
