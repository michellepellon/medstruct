# Code lists

The data files in this folder ship inside the package.

## `aba_codes.csv`

The billing codes of ABA therapy, each with the dates it is valid on: the
adaptive behavior CPT codes before and after 2027-01-01, the HCPCS codes ABA
plans use, and TRICARE's 99366 and 99368. Columns `code`, `valid_from`,
`valid_to`; a blank date leaves that end open. It holds code numbers only,
no descriptions. `medstruct.codes.ABA_CODES` reads it.

## `icd10cm_fy2026_fy2027.txt.gz`

Every ICD-10-CM diagnosis code that exists in US fiscal year 2026
(2025-10-01 to 2026-09-30) or fiscal year 2027 (2026-10-01 to 2027-09-30):
98,424 codes, headers and billable codes alike, upper case, no dot, one per
line, sorted, gzip-compressed. `medstruct.codes.icd10cm_codes()` reads it on
first use. The `diagnosis_code` check looks a code of the ICD-10 form up in
this list, and a code of the ICD-9 form in the ICD-9-CM list below; a code
without a dot can have both forms, and passes when either list has it. A
code in no list it can belong to is flagged.

Fetched from the CDC's National Center for Health Statistics,
https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM/.

| Year | File | Bytes | SHA-256 |
|---|---|---|---|
| FY2026, from 2025-10-01 | `2026/icd10cm-Code%20Descriptions-2026.zip` | 2198159 | `a852eb91b3344ae38476e63816976ee1eeb94dcced7151118324f060e8499f88` |
| FY2027, from 2026-10-01 | `2027/icd10cm-code-descriptions-2027.zip` | 2192779 | `93e3ad6004badf470c55bfe679b748ae88fd9b2b421851e409eec382c7713b9a` |

Each zip holds an order file (`icd10cm-order-2026.txt`,
`icd10cm-order-2027.txt`). It is fixed width; the code is in columns 7 to 13
(`line[6:13].strip()`), headers and billable codes alike. The list here is
the union of the codes of both order files: 98,186 in 2026, 98,403 in 2027.

FY2026 had a mid-year update on 2026-04-01. The CDC publishes no order file
for it, so its tabular XML
(`2026-update/icd10cm-April-1-2026-XML.zip`, SHA-256
`0b50672322cd53b222d007fe703e2708dfa3b34f296eb2016bb3cf2109f0fd64`) was
checked instead: it holds no code of three to six characters that the
October 2025 order file lacks. Its codes of seven characters are not listed
one by one in the XML, so they were not checked.

The uncompressed list has SHA-256
`e6d43b35204d3ae3bad17952f42440b16e32e3d2c1c62e9623a2f859174d95b5`.

## `icd9cm_v32_dx.txt.gz`

Every ICD-9-CM diagnosis code of version 32, with the categories and
subcategories above them: 17,553 codes, upper case, no dot, one per line,
sorted, gzip-compressed. `medstruct.codes.icd9cm_codes()` reads it on first
use.

Version 32 took effect on 2014-10-01 and is the last: ICD-10-CM replaced
ICD-9-CM on 2015-10-01. The list is frozen and needs no refresh.

Fetched 2026-11-17 from CMS, "ICD-9-CM Diagnosis and Procedure Codes:
Abbreviated and Full Code Titles",
https://www.cms.gov/medicare/coding-billing/icd-10-codes/icd-9-cm-diagnosis-procedure-codes-abbreviated-and-full-code-titles

| File | Bytes | SHA-256 |
|---|---|---|
| `https://www.cms.gov/medicare/coding/icd9providerdiagnosticcodes/downloads/icd-9-cm-v32-master-descriptions.zip` | 1079497 | `45a7d05ddcadf124af88375b64cdf068bb1e3f999ce7fdacb91f65f4e6d55f08` |
| `CMS32_DESC_SHORT_DX.txt`, in the zip | 418158 | `b71aeea396939360ba044f3eadaa12dac066525e419c962fc760b15579937404` |
| `CMS32_DESC_LONG_DX.txt`, in the zip | 897559 | `37fee8081daddd6344005890bfeb2d77b18a67e68ce4ed1c1797964b5f554ee9` |

Each DX file has one code per line, without the dot, then its title; the
code is the line's first word. Both give the same 14,567 codes. These are
the codes that can be billed; the files list no category or subcategory.

The headers are derived, not listed by the source. For each code in the file,
every proper prefix of three characters or more is added, or of four
characters or more for an E code, whose category is E and three digits. So
29900 adds 2990 and 299, V793 adds V79, and E8490 adds E849. That gives
2,986 headers, none of them a code that can be billed.

The uncompressed list has SHA-256
`b96db3e07a28c58ef2720183af09f324848347613fe61b553341407b6ba8c8b4`.
