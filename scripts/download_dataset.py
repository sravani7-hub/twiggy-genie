"""Download the public competition release, check its pinned checksum and extract exact files."""
import hashlib, io, pathlib, urllib.request, zipfile, os
URL="https://github.com/neeraj0786/aiopen-r2-datasets/releases/download/twiggy-v1/twiggy_genie_v1.zip"
SHA="c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
target=pathlib.Path("data/official/twiggy_genie_v1")
target.mkdir(parents=True, exist_ok=True)
if all((target/f).exists() for f in ("restaurants.json","dishes.json","intents.json")):
    print("Official dataset already present")
else:
    bundled=pathlib.Path("data/twiggy_genie_v1.zip")
    if bundled.exists():
        blob=bundled.read_bytes()
    else:
        request=urllib.request.Request(URL, headers={"User-Agent":"Twiggy-Genie-Dataset-Setup/1.0"})
        with urllib.request.urlopen(request,timeout=60) as response:
            blob=response.read(2_000_000)
    if hashlib.sha256(blob).hexdigest()!=SHA: raise SystemExit("Dataset checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for filename in ("restaurants.json","dishes.json","intents.json","README.md"):
            (target/filename).write_bytes(z.read("twiggy_genie_v1/"+filename))
    print("Verified official dataset extracted")
