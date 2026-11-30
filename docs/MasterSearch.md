# Master Search

Patient Search and Browse All Patients share the same query engine. Every term must match.
Dropdown filters and shortcut filters combine; choose All patients and All care modes to
avoid narrowing a shortcut search unintentionally. Browsing never changes chart content.

| Shortcut | Searches |
|---|---|
| `name:Bailey` | Patient name, with spelling tolerance |
| `mrn:123456` or `id:123456` | MRN, with literal partial matching |
| `problem:AKI` | Formal problem text across every hospital day |
| `summary:surgery` or `oneliner:surgery` | Patient one-liner and daily clinical summaries |
| `assessment:AKI` | Daily and SOAP assessments |
| `soap:insulin` | SOAP text and structured sections |
| `sandbox:insulin` | Sandbox text |
| `species:Canine` | Species |
| `mode:ER`, `mode:ICU`, `mode:Inpatient` | Current care mode; Hospitalist aliases Inpatient |
| `status:admitted` | Current admission status |
| `text:pancreatitis` or plain text | The chosen Entire chart / Problems scope |

Status values are admitted, transferred, discharged, deceased, and archived. Aliases are
active, IMC, home, and death respectively. Example:

```text
mode:ER status:discharged problem:AKI
name:"Bailey Jones" assessment:AKI
```

Double quotes require literal, case-insensitive phrase matching and disable both fuzzy
spelling and medical expansion for that phrase. They can follow a field shortcut or stand
alone. Explicit field shortcuts search their named fields; unqualified text uses the scope
dropdown. Formal `problem:` text differs from the broader Problems scope, which also
includes daily and SOAP assessments and Sandbox text.

## Synonym dictionary

Medical synonyms starts enabled and has a visible checkbox in both search windows.
Expansions apply to clinical text, never patient names or numeric identifiers. The initial
list is deliberately limited to explicit abbreviation/full-name pairs:

| Abbreviation | Full term | Reference |
|---|---|---|
| AKI | Acute kidney injury | [IRIS guidelines](https://www.iris-kidney.com/iris-guidelines-1) |
| CKD | Chronic kidney disease | [IRIS guidelines](https://www.iris-kidney.com/iris-guidelines-1) |
| CHF | Congestive heart failure | [MSD Veterinary Manual](https://www.msdvetmanual.com/circulatory-system/cardiovascular-system-introduction/abnormalities-of-the-cardiovascular-system-in-animals) |
| DKA | Diabetic ketoacidosis | [Cornell University](https://www.vet.cornell.edu/departments-centers-and-institutes/riney-canine-health-center/canine-health-information/diabetes-dogs) |
| GDV | Gastric dilatation-volvulus | [American College of Veterinary Surgeons](https://www.acvs.org/small-animal/gastric-dilatation-volvulus/) |
| IMHA | Immune-mediated hemolytic anemia | [ACVIM consensus statement](https://academic.oup.com/jvim/article/33/2/313/8448036) |
| UTI | Urinary tract infection | [MSD Veterinary Manual](https://www.msdvetmanual.com/multimedia/table/advantages-and-disadvantages-of-urine-collection-methods) |

The dictionary also accepts the listed British spelling of IMHA's full name and GDV's
dilation/dilatation and “dilation and volvulus” forms. Hyphens and spaces in unquoted clinical
phrases are handled by token matching. Abbreviations require whole-word matches and are
never fuzzy-matched to other short abbreviations. Full terms can still match spelling errors.
The dictionary is defined in `services/search_synonyms.py` and is bundled for offline use.
Reference review: November 16, 2026. Search performs no online requests and sends no chart
content to these reference sites.

This list does not equate symptoms, related diseases, treatments, or broader categories
with diagnoses. For example, azotemia is not an AKI synonym, AKI is not a CKD synonym,
and simple gastric dilation is not automatically treated as GDV.

## Match explanations

Each result carries evidence for every search term: source section, hospital-day date
when applicable, a short excerpt of the saved wording, and highlighted matching words.
The preview's latest-day problem list remains distinct from the historical dated evidence.
Negative, suspected, and resolved mentions remain searchable; evidence reports what was
written rather than inferring diagnoses.

New searches sort Match ascending: literal matches, similar spelling, synonym expansion,
then expansion with similar spelling. The column remains manually sortable along with
the other columns. The browser remembers its geometry, column state, and preview divider.
