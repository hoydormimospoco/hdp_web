#!/usr/bin/env python3
"""Merge feed updates through temporary branches; finish episode releases after Pages."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from sync_feed import validate_catalogue

ROOT = Path(__file__).resolve().parents[1]
MARKER = "HDP_AUTO_RELEASE_V1"
CATALOGUE_FILES = ("episodes.json", "data/catalogo-local.js")
STABLE_TAG = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


def git(root, *args, check=True):
    return subprocess.run(
        ["git", *args], cwd=root, text=True, encoding="utf-8",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check,
    )


def gh(root, *args):
    return subprocess.run(
        ["gh", *args], cwd=root, text=True, encoding="utf-8",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout


def version_key(tag):
    match = STABLE_TAG.fullmatch(tag)
    return tuple(map(int, match.groups())) if match else None


def stable_tags(root):
    return sorted(
        (tag for tag in git(root, "tag", "--list").stdout.splitlines()
         if version_key(tag) is not None),
        key=version_key,
    )


def next_version(tags):
    versions = [version_key(tag) for tag in tags if version_key(tag) is not None]
    if not versions:
        raise ValueError("No hay ningún tag estable X.Y.Z. No se inventará una versión.")
    major, minor, patch = max(versions)
    return f"{major}.{minor}.{patch + 1}"


def checked_catalogues(root):
    """Only import missing records; never silently discard historical records."""
    before = json.loads(git(root, "show", "HEAD:episodes.json").stdout)
    after = json.loads((root / "episodes.json").read_text(encoding="utf-8"))
    before_ids, after_ids = validate_catalogue(before), validate_catalogue(after)
    if not before_ids <= after_ids:
        raise ValueError("El catálogo perdería episodios existentes.")
    current = {ep["id"]: ep for ep in after["episodes"]}
    for previous in before["episodes"]:
        updated = current[previous["id"]]
        if not previous.get("importedFromFeed") and updated != previous:
            raise ValueError(f"Se modificaría un episodio histórico: {previous['id']}")
        if previous.get("importedFromFeed"):
            # Never overwrite previously curated types, tags or keywords;
            # only feed-owned attributes and previously missing platform links.
            feed_fields = {"title", "description", "date", "duration", "image", "ivoox"}
            for key, value in previous.items():
                if key in feed_fields or (key in {"spotify", "youtube"} and not value):
                    continue
                if updated.get(key) != value:
                    raise ValueError(f"Se modificaría el campo protegido {key}: {previous['id']}")
    added = [ep for ep in after["episodes"] if ep["id"] not in before_ids]
    if any(not ep.get("importedFromFeed") for ep in added):
        raise ValueError("El nuevo registro no está marcado como importado del RSS.")
    backup = (root / "data/catalogo-local.js").read_text(encoding="utf-8").strip()
    prefix = "window.HDP_LOCAL_DATA = "
    if not backup.startswith(prefix) or not backup.endswith(";"):
        raise ValueError("Respaldo local inválido.")
    snapshot = json.loads(backup[len(prefix):-1])
    config = json.loads((root / "config.json").read_text(encoding="utf-8"))
    if snapshot != {"episodes": after, "config": config}:
        raise ValueError("El respaldo local no coincide con el catálogo y su configuración.")
    return added


def markdown_text(value):
    # Feed titles are data, not Markdown, mentions or shell code.
    text = " ".join(str(value).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("@", "&#64;")
    return re.sub(r"([\\`*_{}\[\]()#!|])", r"\\\1", text)


def release_notes(episodes):
    lines = ["## Nuevos programas de Hoy Dormimos Poco", ""]
    for ep in episodes:
        lines.append("- **" + markdown_text(ep["title"]) + "**")
        genre = " · ".join(markdown_text(x) for x in ep["categories"])
        lines.append("  - " + markdown_text(ep["programType"]) + " · " + genre)
        platforms = ["iVoox"] + [name for key, name in (("spotify", "Spotify"), ("youtube", "YouTube")) if ep.get(key)]
        lines.append("  - Enlaces disponibles: " + ", ".join(platforms) + ".")
        if ep.get("classificationPending"):
            lines.append("  - Clasificación provisional, pendiente de revisión.")
    lines += ["", "- Actualizado el archivo de programas y el expositor de la última publicación.",
              "- El último episodio permanece excluido del recomendador aleatorio.",
              "- Generadas las páginas permanentes de los episodios y actualizado el sitemap.",
              "", "Publicación automática a partir del RSS de iVoox."]
    return "\n".join(lines) + "\n"


def make_branch(added, version, run_id, attempt):
    # Never interpolate raw episode titles or untrusted environment values.
    if not re.fullmatch(r"[0-9]+", run_id) or not re.fullmatch(r"[0-9]+", attempt):
        raise ValueError("Identificadores de ejecución inválidos.")
    if len(added) == 1:
        title = added[0]["title"]
        code = re.match(r"^\s*(\d+)[xX×](\d+)", title)
        if code:
            label = f"{code[1]}x{code[2]}"
        else:
            identifier = added[0]["id"].rsplit("/", 1)[-1]
            if not identifier.isdigit():
                raise ValueError("El identificador del nuevo episodio no es numérico.")
            label = identifier
        base = f"episodio-{label}"
    elif added:
        base = f"episodios-{version}"
    else:
        base = "catalogo"
    return f"auto/{base}-{run_id}-{attempt}"


def commit_catalogue(root, run_id, attempt):
    root = Path(root)
    base = git(root, "rev-parse", "HEAD").stdout.strip()
    remote = git(root, "rev-parse", "refs/remotes/origin/main").stdout.strip()
    if base != remote:
        raise ValueError("La revisión de partida no coincide con origin/main.")
    added = checked_catalogues(root)
    git(root, "add", "--", *CATALOGUE_FILES)
    staged = git(root, "diff", "--cached", "--name-only").stdout.splitlines()
    if not staged:
        print("Catálogo sin cambios. No se crea ninguna rama ni tag.")
        return None
    if not set(staged) <= set(CATALOGUE_FILES):
        raise ValueError("Hay archivos ajenos al catálogo en el área de preparación.")
    version = next_version(stable_tags(root)) if added else None
    branch = make_branch(added, version, run_id, attempt)
    git(root, "config", "user.name", "github-actions[bot]")
    git(root, "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git(root, "switch", "-c", branch)
    if added:
        message = "Añadir episodio de HdP (" + version + ")" if len(added) == 1 else "Añadir episodios de HdP (" + version + ")"
    else:
        message = "Actualizar información y enlaces del catálogo de HdP"
    git(root, "commit", "-m", message)
    # The branch is real on the remote. A failed merge leaves it available
    # for inspection instead of overwriting somebody else's work.
    git(root, "push", "origin", f"HEAD:refs/heads/{branch}")
    git(root, "switch", "-C", "main", base)
    git(root, "merge", "--no-ff", branch, "-m", f"Integrar {branch}")
    merged = git(root, "rev-parse", "HEAD").stdout.strip()
    refs = ["HEAD:refs/heads/main"]
    if version:
        annotation = MARKER + "\n\n" + release_notes(added)
        git(root, "tag", "-a", "--cleanup=verbatim", version, "-m", annotation)
        refs.append(f"refs/tags/{version}:refs/tags/{version}")
    # Atomic non-force push: if main advanced or the tag already exists,
    # neither main nor the release tag is overwritten.
    git(root, "push", "--atomic", "origin", *refs)
    deleted = git(root, "push", "origin", f":refs/heads/{branch}", check=False)
    if deleted.returncode:
        print(f"::warning::La rama temporal {branch} se ha conservado.")
    print(f"Integrado {branch} en main: {merged}")
    if version:
        print(f"Tag {version} reservado; la release se publicará tras desplegar la web.")
    return version


def auto_tags_at_revision(root, revision):
    """Find only this automation's annotated tags reachable from the deployed SHA."""
    candidates = []
    for tag in stable_tags(root):
        ref = f"refs/tags/{tag}"
        if git(root, "cat-file", "-t", ref).stdout.strip() != "tag":
            continue
        annotation = git(root, "for-each-ref", "--format=%(contents)", ref).stdout
        if not annotation.startswith(MARKER + "\n\n"):
            continue
        ancestor = git(root, "merge-base", "--is-ancestor", ref + "^{commit}", revision, check=False)
        if ancestor.returncode == 1:
            continue
        if ancestor.returncode:
            raise ValueError(f"No se pudo validar la revisión del tag {tag}.")
        candidates.append((tag, annotation.split("\n\n", 1)[1].strip() + "\n"))
    return candidates


def pending_releases(root, revision, repository, gh_command=gh):
    candidates = auto_tags_at_revision(root, revision)
    if not candidates:
        return []
    pages = json.loads(gh_command(root, "api", "--paginate", "--slurp",
                                  f"repos/{repository}/releases?per_page=100"))
    existing = {release["tag_name"] for page in pages for release in page}
    return [(tag, notes) for tag, notes in candidates if tag not in existing]


def create_releases(root, revision, repository, gh_command=gh):
    pending = pending_releases(root, revision, repository, gh_command)
    tags = stable_tags(root)
    for tag, notes in pending:
        with tempfile.TemporaryDirectory() as tmp:
            notes_file = Path(tmp) / "notes.md"
            notes_file.write_text(notes, encoding="utf-8")
            # Verify the existing remote tag; never let gh accidentally tag
            # another commit. Keep a delayed old release from becoming Latest.
            args = ["release", "create", tag, "--repo", repository, "--verify-tag",
                    "--title", tag, "--notes-file", str(notes_file)]
            if tags and tag != tags[-1]:
                args.append("--latest=false")
            print(gh_command(root, *args).strip())
            print(f"Release {tag} publicada.")
    if not pending:
        print("No hay releases de episodios pendientes.")
    return [tag for tag, _ in pending]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["commit", "pending", "release"])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--revision", default="HEAD")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.command == "commit":
            commit_catalogue(root, os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
        elif args.command == "pending":
            print("true" if pending_releases(root, args.revision, os.environ["GITHUB_REPOSITORY"]) else "false")
        else:
            create_releases(root, args.revision, os.environ["GITHUB_REPOSITORY"])
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError):
            print(error.stderr, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
