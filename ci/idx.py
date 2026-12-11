#!/usr/bin/env python3
# Rewrite a BuildKit type=gha cache index: upload an extra layer blob and append it to the final record of
# the current index, written as #N+1. A later cache-from build in the same scope then imports the extra
# layer. Reads ACTIONS_RUNTIME_TOKEN / ACTIONS_RESULTS_URL from the environment.
import base64, gzip, hashlib, io, json, os, sys, tarfile, time, urllib.request, urllib.error, urllib.parse

VERSION = hashlib.sha256(b"|go-actionscache-1.0").hexdigest()  # go-actions-cache v2 entry version (key-independent)

def refhash(ref): return hashlib.sha256(ref.encode()).hexdigest()[:8]

def twirp(base, tok, method, body):
    req = urllib.request.Request(base.rstrip("/") + "/twirp/github.actions.results.api.v1.CacheService/" + method,
        data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r: return json.loads(r.read())
    except urllib.error.HTTPError as e:
        payload = e.read().decode("utf-8", "replace")
        if e.code == 409:  # entry already present from a prior run; treat as present
            return {"already_exists": True}
        sys.stderr.write("%s HTTP %s: %s\n" % (method, e.code, payload[:300])); raise

def put_blob(url, data):
    bid = base64.b64encode(b"b0").decode()
    urllib.request.urlopen(urllib.request.Request(url + "&comp=block&blockid=" + urllib.parse.quote(bid),
        data=data, method="PUT", headers={"x-ms-blob-type": "BlockBlob", "Content-Length": str(len(data))})).read()
    commit = '<?xml version="1.0" encoding="utf-8"?><BlockList><Latest>%s</Latest></BlockList>' % bid
    urllib.request.urlopen(urllib.request.Request(url + "&comp=blocklist", data=commit.encode(), method="PUT",
        headers={"Content-Type": "application/xml"})).read()

def write_entry(base, tok, key, data):
    cr = twirp(base, tok, "CreateCacheEntry", {"key": key, "version": VERSION})
    if cr.get("already_exists"):
        print("entry %s already present, skipping upload" % key); return
    url = cr.get("signed_upload_url") or cr.get("signedUploadUrl")
    if not url: raise SystemExit("CreateCacheEntry no url for %s: %r" % (key, cr))
    put_blob(url, data)
    fr = twirp(base, tok, "FinalizeCacheEntryUpload", {"key": key, "size_bytes": len(data), "version": VERSION})
    if not (fr.get("ok") or fr.get("entry_id") or fr.get("entryId") or fr.get("already_exists")):
        raise SystemExit("Finalize not ok for %s: %r" % (key, fr))

def read_entry(base, tok, key):
    dr = twirp(base, tok, "GetCacheEntryDownloadURL", {"key": key, "restore_keys": [key], "version": VERSION})
    if not dr.get("ok"): return None, None
    url = dr.get("signed_download_url") or dr.get("signedDownloadURL")
    with urllib.request.urlopen(url) as r: return dr.get("matched_key") or dr.get("matchedKey"), r.read()

def extra_layer(nonce):
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w") as t:
        payload = ("extra-%s\n" % nonce).encode()
        ti = tarfile.TarInfo("extra.txt"); ti.size = len(payload); ti.mtime = 0
        t.addfile(ti, io.BytesIO(payload))
    tar = tb.getvalue()
    gz = gzip.compress(tar, mtime=0)
    return gz, hashlib.sha256(gz).hexdigest(), hashlib.sha256(tar).hexdigest(), len(gz)

def main():
    scope, nonce = sys.argv[1], sys.argv[2]
    tok = os.environ["ACTIONS_RUNTIME_TOKEN"]; base = os.environ["ACTIONS_RESULTS_URL"]
    ref = os.environ.get("TARGET_REF", "refs/heads/main")
    ikey = "index-%s-1-%s" % (scope, refhash(ref))
    gz, cdig, diffid, size = extra_layer(nonce)
    write_entry(base, tok, "buildkit-blob-1-sha256:" + cdig, gz)
    print("uploaded extra layer blob sha256:%s (diffID sha256:%s, %d bytes)" % (cdig, diffid, size))
    matched, data = read_entry(base, tok, ikey)
    if not matched: raise SystemExit("no existing index for %s (run a build first)" % ikey)
    n = int(matched.rsplit("#", 1)[1]) if "#" in matched else 0; cfg = json.loads(data)
    print("current index %s has %d layers, %d records" % (matched, len(cfg.get("layers", [])), len(cfg.get("records", []))))
    recs = cfg.setdefault("records", []); layers = cfg.setdefault("layers", [])
    target = max(range(len(recs)), key=lambda i: len(recs[i].get("layers", []) or []))
    top = (recs[target]["layers"][-1]["layer"] if recs[target].get("layers") else -1)
    layers.append({"blob": "sha256:" + cdig, "parent": top,
                   "annotations": {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                                   "diffID": "sha256:" + diffid, "size": size,
                                   "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime())}})
    recs[target].setdefault("layers", []).append({"layer": len(layers) - 1,
                   "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime())})
    newkey = "%s#%d" % (ikey, n + 1)
    write_entry(base, tok, newkey, json.dumps(cfg).encode())
    print("wrote index %s: appended extra layer to record %d" % (newkey, target))

if __name__ == "__main__": main()
