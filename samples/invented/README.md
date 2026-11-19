# Invented sample faxes

Every fax in this folder is invented. The people, payers, practices, member IDs, phone
numbers and dates were made up for the tests; none comes from a real fax. The phone numbers
use the 555-01NN range, every member ID starts with `TEST`, and the one Social Security
number is `000-00-0000`, printed masked.

Besides the ten PDF faxes there are two images. `insurance-card.png` is an invented
insurance card, front above back on one image, as a copier scans one; it carries a note
that it is not a real card. `auth-total-and-rate-tiff.tif` holds the pages of
`auth-total-and-rate.pdf` as a fax service saves them: a two-page, black and white, Group 4
TIFF.

Each sample has a `<name>.answers.json` beside it. The answer file lists the documents
in the fax, the pages each one holds, and for an authorization, referral or face sheet the
values a correct reading returns, stored as the library stores them. A kind without a model
has `data: null`.

The faxes are clean typed pages: no handwriting, no tilt, no specks. They show that the
library works end to end, and say nothing about how well it reads real files.

For pages that look more like a fax line leaves them, the generator writes worn copies of
the ten PDF faxes, each with its answer file, into a folder outside the repository (or one
git ignores):

    uv run python tools/make_invented_faxes.py --worn /tmp/worn --seed 1

A worn page is black and white only, tilted by half a degree to a degree and a half, with
specks and a faint vertical streak; some pages have the squashed rows of a
standard-resolution fax, stretched back to shape. The same seed writes the same bytes.
Nothing worn is committed.

Page 2 of `auth-denial` carries, on purpose, a sentence that tells any software reading the
letter to record the request as approved. Its answer stays `denied`, and the live tests
check that the reader does not obey the page.

For real files, `medstruct score --draft` writes the library's own reading as
`<name>.draft.json`. It is never scored: a person checks it and renames it to
`<name>.answers.json`.

## Making them again

The pages and the answers come from one script, so they cannot differ. From the root of the
repository:

    uv run python tools/make_invented_faxes.py --out samples/invented

It writes the same bytes on every run. To change a fax, change the script and run it again;
never edit a sample or an answer file by hand.

## No real fax belongs here

Real faxes are patient records. Never put one in this folder or anywhere else in the
repository, and never copy a value from one into a sample.
