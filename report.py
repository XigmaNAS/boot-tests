#!/usr/bin/env python3
"""Write the report of one or more boot tests: a Markdown summary and a single HTML file."""
import argparse, base64, glob, html, json, os


def load(root):
    for path in sorted(glob.glob(os.path.join(root, '**', 'result.json'), recursive=True)):
        with open(path) as f:
            result = json.load(f)
        folder = os.path.dirname(path)
        result['dir'] = os.path.relpath(folder, root)
        result['shots'] = sorted(glob.glob(os.path.join(folder, 'boot-*.png')))
        result['console'] = os.path.join(folder, 'console.png')
        result['steps'] = sorted(glob.glob(os.path.join(folder, 'install-*.png'))) + sorted(glob.glob(os.path.join(folder, 'upgrade-*.png')))
        result['ok'] = bool(result['checks']) and all(c['ok'] for c in result['checks'])
        yield result


def label(path):
    name = os.path.splitext(os.path.basename(path))[0]
    return '%d s' % int(name.split('-')[1]) if name.startswith('boot-') else name


def blocks(results, source):
    """The same HTML is valid in the summary of GitHub and in a file, only the images differ."""
    out = ['<h2>Boot test: %d of %d images passed</h2>' % (sum(r['ok'] for r in results), len(results)),
           '<table><tr><th>Image</th><th>Test</th><th>Firmware</th><th>Result</th></tr>']
    for r in results:
        out.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                   % (html.escape(r['image']), html.escape(r.get('media', '')), r['firmware'], 'OK' if r['ok'] else 'FAIL'))
    out.append('</table>')
    for r in results:
        out.append('<details%s><summary><b>%s</b> %s (%s)</summary>'
                   % ('' if r['ok'] else ' open', 'OK' if r['ok'] else 'FAIL', html.escape(r['image']), r['firmware']))
        out.append('<ul>%s</ul>' % ''.join('<li>%s %s %s</li>' % ('WARN' if c.get('warn') else 'OK' if c['ok'] else 'FAIL', html.escape(c['name']),
                                                                  html.escape(c['detail'])) for c in r['checks']))
        for shots, width in ((r['shots'], 240), (r['steps'], 240), ([r['console']], 720)):
            out.append('<p>%s</p>' % ' '.join(
                '<img src="%s" width="%d" alt="%s" title="%s">' % (source(r, p), width, label(p), label(p))
                for p in shots if os.path.exists(p)))
        out.append('</details>')
    return '\n'.join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('results', help='folder with the results of boot_test.py')
    p.add_argument('--images', help='address of the published screenshots, for the summary')
    p.add_argument('--summary', help='Markdown file to append to')
    p.add_argument('--html', default='report.html')
    args = p.parse_args()
    results = list(load(args.results))
    if not results:
        raise SystemExit('no result found in ' + args.results)

    def inline(result, path):
        with open(path, 'rb') as f:
            return 'data:image/png;base64,' + base64.b64encode(f.read()).decode()

    with open(args.html, 'w') as f:
        f.write('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                '<title>XigmaNAS boot test</title><style>body{font-family:sans-serif;background:#0d1117;'
                'color:#e6edf3;margin:16px}td,th{border:1px solid #30363d;padding:6px;text-align:left}'
                'table{border-collapse:collapse}img{max-width:100%}details{margin:12px 0}</style>\n'
                + blocks(results, inline))
    if args.summary and args.images:
        def published(result, path):
            return '%s/%s/%s' % (args.images, result['dir'], os.path.basename(path))

        with open(args.summary, 'a') as f:
            f.write(blocks(results, published) + '\n')


if __name__ == '__main__':
    main()
