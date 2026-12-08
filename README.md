# aljoby.github.io

Personal academic website of Walid Aljoby.

- `index.html`: the homepage, including the photo and a built-in copy of the publication list.
- `sec521.html`: the course page for SEC 521 Network Security.
- `publications.json`: the publication list. The page reads it when it loads.
- `scripts/update_publications.py`: finds new papers from ORCID and OpenAlex.
- `.github/workflows/update-publications.yml`: runs the script every Monday and opens a pull request when it finds something.

## Weekly updates

Every Monday the workflow looks up the works linked to ORCID iD 0000-0002-0976-9962. If it finds a new paper, a published version of a preprint, or a missing DOI or arXiv link, it opens a pull request titled "New publications found for your website". Merge it and the site updates within a minute or two. To run it now: **Actions > Update publications > Run workflow**.

New papers go in the **Recently added** group. To move one to a topic, edit its `"g"` in `publications.json`:

| key     | group                                     |
|---------|-------------------------------------------|
| `ibn`   | Intent-based and autonomous networks      |
| `sec`   | Intrusion detection and cyber defense     |
| `iot`   | Secure learning and IoT systems           |
| `sdn`   | Performance-oriented bandwidth allocation |
| `early` | Earlier work                              |

Other fields: `"sel": 1` adds a paper to Selected papers; `"tag"` is the short venue name shown at the left; `"k"` is `j` (journal), `c` (conference) or `p` (preprint).

To stop a paper from being suggested again, add its title to `"exclude"`. To get the † mark on a new student's name, add the name to `"students"`.

The workflow only touches `publications.json`. The homepage shows the newer of `publications.json` and its own built-in copy, so the list never disappears. Bio, news, teaching and the rest are edited by hand in `index.html`.
