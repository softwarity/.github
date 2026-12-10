#!/usr/bin/env python3
"""Writes profile/README.md: the organisation's public repositories, grouped as profile/groups.json
says, each with live badges (build on the default branch, latest release and the commits since,
published package and its downloads, coverage, last commit and open pull requests), then the
fixed part of profile/README.template.md.

The badges are images rendered when the page is viewed: their numbers stay live between two runs.
What a run fixes is only the list itself: which repositories, which group, which package, which
workflow is the build, and whether a coverage service knows the repository.

Reads GitHub through the GitHub CLI (`gh`, with GH_TOKEN; public data only), and the public APIs
of npm, Docker Hub, Maven Central and Codecov.

  scripts/profile.py            writes profile/README.md
  scripts/profile.py --check    exits 1 when profile/README.md is not up to date
"""
import json, os, re, subprocess, sys, time, urllib.request
from urllib.parse import quote

ORG = 'softwarity'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, 'profile', 'README.template.md')
GROUPS = os.path.join(ROOT, 'profile', 'groups.json')
README = os.path.join(ROOT, 'profile', 'README.md')
MARK = '<!-- REPOSITORIES -->'
OTHER = 'Other'
# The workflow that builds the default branch, by file name; else the latest one a push ran there.
CI = ['ci.yml', 'main.yml', 'unit-tests.yml', 'build_and_publish.yml', 'build.yml']
NOT_CI = re.compile(r'release|tag|bump|sync|mirror|graph|dependabot', re.I)
VERSION = re.compile(r'(?:^|-)v?(\d+(?:\.\d+)+)$')
SHIELDS = 'https://img.shields.io'
NONE = '-'
# A longer description squeezes the badge columns, and GitHub shrinks the badges to fit.
SHORT = 72


def gh(path):
    """Every item of a paginated API list, or the one object of a plain call."""
    out = subprocess.run(['gh', 'api', '--paginate', '--slurp', path], capture_output=True, text=True, check=True).stdout
    return [item for page in json.loads(out) for item in (page if isinstance(page, list) else [page])]


def first(path):
    """One page of an API call, unpaginated; None when GitHub answers 404."""
    run = subprocess.run(['gh', 'api', path], capture_output=True, text=True)
    return json.loads(run.stdout) if run.returncode == 0 else None


def fetch(url, tries=3):
    """A public JSON API, or None when it fails: a missing number never stops the page."""
    for attempt in range(tries - 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'profile-generator', 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=20) as res:
                return json.load(res)
        except Exception:  # noqa: BLE001 - Maven Central's search fails one call in a few
            time.sleep(2 * (attempt + 1))
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'profile-generator', 'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.load(res)
    except Exception as err:  # noqa: BLE001 - one service down costs its column, not the page
        print(f'  {url}: {err}', file=sys.stderr)
        return None


def img(alt, src, href):
    return f'[![{alt}]({src})]({href})'


def shield(path, **query):
    q = '&'.join(f'{k}={quote(str(v), safe="")}' for k, v in query.items())
    return f'{SHIELDS}/{path}' + (f'?{q}' if q else '')


# --- what the whole organisation publishes, read once -------------------------------------------

about = {}  # npm package -> its description, the fallback of an empty repository description


def npm_packages():
    """Repository name -> the scope's npm packages that come from it; and each package's description."""
    found = fetch('https://registry.npmjs.org/-/v1/search?text=%40' + ORG + '&size=250') or {'objects': []}
    by_repo = {}
    for o in found['objects']:
        p = o['package']
        if not p['name'].startswith(f'@{ORG}/'):
            continue
        m = re.search(rf'github\.com/{ORG}/([^/.#]+)', (p.get('links') or {}).get('repository', ''))
        base = p['name'].split('/', 1)[1]
        by_repo.setdefault(m.group(1) if m else base, []).append(p['name'])
        about[p['name']] = p.get('description') or ''
    return by_repo


def docker_images():
    found = fetch(f'https://hub.docker.com/v2/repositories/{ORG}/?page_size=100') or {'results': []}
    return {r['name'] for r in found['results']}


def maven_artifacts(names):
    """Repository name -> (groupId, artifactId) of its main Maven Central artifact: the one named after
    the repository, or ending in -<repository> (quarkus-granted); never a -parent or -deployment."""
    # central.sonatype.com, not search.maven.org: the latter times out more often than it answers.
    found = fetch(f'https://central.sonatype.com/solrsearch/select?q=g:io.{ORG}&rows=100&wt=json')
    docs = [d for d in (found or {}).get('response', {}).get('docs', []) if d.get('p') != 'pom'
            and not d['a'].endswith(('-parent', '-deployment'))]
    by_repo = {}
    for name in names:
        hit = next((d for d in docs if d['a'] == name), None) or next((d for d in docs if d['a'].endswith('-' + name)), None)
        if hit:
            by_repo[name] = (hit['g'], hit['a'])
    return by_repo


# --- one repository ------------------------------------------------------------------------------

def build(r):
    """The status badge of the workflow that builds the default branch."""
    listed = first(f"repos/{ORG}/{r['name']}/actions/workflows?per_page=100") or {'workflows': []}
    workflows = [w for w in listed['workflows'] if w['state'] == 'active' and w['path'].startswith('.github/')]
    by_file = {w['path'].rsplit('/', 1)[-1]: w['path'] for w in workflows}
    path = next((by_file[f] for f in CI if f in by_file), None)
    if path is None and workflows:
        runs = first(f"repos/{ORG}/{r['name']}/actions/runs?branch={quote(r['default_branch'])}&event=push&per_page=30")
        path = next((run['path'] for run in (runs or {}).get('workflow_runs', []) if not NOT_CI.search(run['path'])), None)
    if path is None:
        return NONE
    file = path.rsplit('/', 1)[-1]
    branch = r['default_branch']
    # Shields rather than GitHub's own badge: GitHub's carries the workflow's name, so every row
    # would have a badge of its own width.
    return img(f'build {file}', shield(f"github/actions/workflow/status/{ORG}/{r['name']}/{file}", branch=branch, label='build'),
               f"{r['html_url']}/actions/workflows/{file}?query={quote('branch:' + branch)}")


def release(r):
    """The latest release, else the highest version tag, and the commits on main since."""
    repo = f"{ORG}/{r['name']}"
    latest = first(f'repos/{repo}/releases/latest')
    if latest:
        ref, tag = 'latest', latest['tag_name']
        version = img('release', shield(f'github/v/release/{repo}', label='release'), f"{r['html_url']}/releases/latest")
    else:
        tags = [t['name'] for t in gh(f'repos/{repo}/tags?per_page=100') if VERSION.search(t['name'])]
        if not tags:
            return NONE
        ref = tag = max(tags, key=lambda t: tuple(int(n) for n in VERSION.search(t).group(1).split('.')))
        version = img('tag', shield('badge/tag-' + ref.replace('-', '--') + '-blue'), f"{r['html_url']}/tree/{quote(ref)}")
    since = img('unreleased commits', shield(f'github/commits-since/{repo}/{quote(ref, safe="")}', label='unreleased'),
                f"{r['html_url']}/compare/{quote(tag)}...{r['default_branch']}")
    return f'{version}<br>{since}'


def package(r, npm, docker, maven, extra_docker):
    """Where the repository is published, with its version there and its downloads."""
    name = r['name']
    cells = []
    pkgs = npm.get(name, [])
    if pkgs:
        main = main_package(name, pkgs)
        page = f'https://www.npmjs.com/package/{main}'
        cells.append(img('npm', shield(f'npm/v/{main}', label='npm'), page))
        cells.append(img('npm downloads', shield(f'npm/dm/{main}', label='downloads'), page))
        more = len(pkgs) - 1  # plain text: a <sub> has no line height and overlaps the next badge
        if more:
            cells.append(f'[+{more} npm package{"s" if more > 1 else ""}](https://www.npmjs.com/search?q={quote(chr(64) + ORG)})')
    for image in extra_docker.get(name, [name]):
        if image in docker:
            page = f'https://hub.docker.com/r/{ORG}/{image}'
            cells.append(img(f'docker {image}', shield(f'docker/pulls/{ORG}/{image}', label=f'{image} pulls'), page))
    if name in maven:
        g, a = maven[name]
        cells.append(img('maven central', shield(f'maven-central/v/{g}/{a}', label='maven'),
                         f'https://central.sonatype.com/artifact/{g}/{a}'))
    return '<br>'.join(cells) or NONE


def coverage(r):
    """Codecov's badge, when Codecov has a report for the default branch."""
    found = fetch(f"https://api.codecov.io/api/v2/github/{ORG}/repos/{r['name']}/")
    if not found or not (found.get('totals') or {}).get('coverage'):
        return NONE
    base = f"https://codecov.io/gh/{ORG}/{r['name']}"
    return img('coverage', f"{base}/branch/{quote(r['default_branch'])}/graph/badge.svg", base)


def activity(r):
    repo = f"{ORG}/{r['name']}"
    commit = img('last commit', shield(f'github/last-commit/{repo}'), f"{r['html_url']}/commits/{r['default_branch']}")
    prs = img('open pull requests', shield(f'github/issues-pr/{repo}', label='PRs'), f"{r['html_url']}/pulls")
    return f'{commit}<br>{prs}'


def main_package(name, pkgs):
    return next((p for p in pkgs if p.endswith('/' + name)), sorted(pkgs, key=len)[0]) if pkgs else None


def project(r, describe, npm):
    text = (r['description'] or describe.get(r['name']) or about.get(main_package(r['name'], npm.get(r['name'], []))) or '')
    text = ' '.join(text.split())
    if len(text) > SHORT:
        text = text[:SHORT].rsplit(' ', 1)[0].rstrip(',;:.-') + '...'
    text = text.replace('|', '\\|')
    cell = f"**[{r['name']}]({r['html_url']})**"
    if r.get('homepage'):
        cell += f" <sub>[site]({r['homepage']})</sub>"
    # Plain text, not <sub>: GitHub's stylesheet gives <sub> no line height, its second line would
    # overlap the first.
    return cell + (f'<br>{text}' if text else '')


def main():
    conf = json.load(open(GROUPS, encoding='utf-8'))
    hidden = set(conf.get('hidden', []))
    repos = {r['name']: r for r in gh(f'orgs/{ORG}/repos?type=public&per_page=100')
             if not r['archived'] and not r['private'] and r['name'] not in hidden and r['name'] != '.github'}
    groups = [(g['name'], [n for n in g['repos'] if n in repos]) for g in conf['groups']]
    placed = {n for _, names in groups for n in names}
    loose = sorted((n for n in repos if n not in placed), key=str.lower)
    if loose:
        print(f'not in profile/groups.json, listed under {OTHER}: {", ".join(loose)}', file=sys.stderr)
        groups.append((OTHER, loose))

    npm, docker, maven = npm_packages(), docker_images(), maven_artifacts(repos)
    lines = []
    for title, names in groups:
        if not names:
            continue
        lines += [f'| {title} | Build | Release | Package | Coverage | Activity |', '|---|---|---|---|---|---|']
        for name in names:
            r = repos[name]
            print(f'  {name}', file=sys.stderr)
            lines.append(' | '.join(['', project(r, conf.get('describe', {}), npm), build(r), release(r),
                                     package(r, npm, docker, maven, conf.get('docker', {})), coverage(r), activity(r), '']).strip())
        lines.append('')

    template = open(TEMPLATE, encoding='utf-8').read()
    if MARK not in template:
        sys.exit(f'{TEMPLATE} has no {MARK} line')
    page = template.replace(MARK, '\n'.join(lines).rstrip())
    if '--check' in sys.argv[1:]:
        current = open(README, encoding='utf-8').read() if os.path.exists(README) else ''
        sys.exit(0 if current == page else 1)
    open(README, 'w', encoding='utf-8').write(page)
    print(f'{README}: {sum(len(n) for _, n in groups)} repositories in {sum(1 for _, n in groups if n)} groups')


if __name__ == '__main__':
    main()
