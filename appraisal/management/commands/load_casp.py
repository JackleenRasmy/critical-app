"""Extract the CASP PDFs to JSON, validate them and load them into the database.

    python manage.py load_casp                 # extract PDFs -> JSON -> DB
    python manage.py load_casp --from-json     # load existing JSON only (no PDF processing)
    python manage.py load_casp --extract-only  # write/validate JSON, do not touch the DB
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from appraisal.services import casp_store, scoring


class Command(BaseCommand):
    help = "Extract, validate and import CASP checklists."

    def add_arguments(self, parser):
        parser.add_argument("--pdf-dir", default=str(settings.CASP_PDF_DIR))
        parser.add_argument("--from-json", action="store_true", help="Import existing JSON files without reading PDFs.")
        parser.add_argument("--extract-only", action="store_true", help="Write JSON + validation report only.")
        parser.add_argument("--activate", choices=["if_none", "always", "never"], default="if_none")

    def handle(self, *args, **opts):
        json_files, failed = [], 0
        if opts["from_json"]:
            json_files = sorted(Path(settings.CASP_JSON_DIR).glob("*.json"))
            if not json_files:
                raise CommandError(f"No JSON files in {settings.CASP_JSON_DIR}. Run without --from-json first.")
        else:
            pdfs = sorted(Path(opts["pdf_dir"]).glob("*.pdf"))
            if not pdfs:
                raise CommandError(f"No PDF files found in {opts['pdf_dir']}.")
            for pdf in pdfs:
                try:
                    data, out = casp_store.extract_to_json(pdf)
                except Exception as exc:
                    failed += 1
                    self.stderr.write(self.style.ERROR(f"FAILED  {pdf.name}: {exc}"))
                    continue
                v = data["validation"]
                st = v["stats"]
                line = (f"{v['status'].upper():7} {data['design_key']:38} v{data['version']:13} "
                        f"{st['questions_answerable']:2} questions, {st['strings_verified_independent'] + st['strings_verified_primary_only']} strings verified")
                self.stdout.write(self.style.SUCCESS(line) if v["status"] == "passed" else self.style.ERROR(line))
                for e in v["errors"]:
                    self.stderr.write(f"          error: {e}")
                for w in v["warnings"]:
                    self.stdout.write(f"          note: {w}")
                if v["status"] != "passed":
                    failed += 1
                json_files.append(out)

        if not opts["extract_only"]:
            for jf in json_files:
                try:
                    checklist, created = casp_store.import_json_file(jf, activate=opts["activate"])
                except casp_store.ChecklistError as exc:
                    failed += 1
                    self.stderr.write(self.style.ERROR(f"NOT IMPORTED {jf.name}: {exc}"))
                    continue
                self.stdout.write(f"{'imported' if created else 'unchanged':9} {checklist} "
                                  f"[{'active' if checklist.is_active else 'inactive'}]")
            n = scoring.ensure_profiles()
            self.stdout.write(f"Scoring profiles ready ({n} created).")
        if failed:
            raise CommandError(f"{failed} checklist(s) failed extraction, validation or import.")
        self.stdout.write(self.style.SUCCESS("CASP checklist library is up to date."))
