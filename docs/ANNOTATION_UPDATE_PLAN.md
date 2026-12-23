# Plan: December 2026 annotation update (X. elegans, X. schlechteri, X. viscosa)

## Context
The PI sent a new Blast2GO annotation release (2–3 Dec 2026) for X. elegans and X. schlechteri, plus the first annotation of a new species, X. viscosa. They are in `all_data/to_add/`:
- `Tables for Xerophyta Data Explorer (Oliver)/<species>/`, three tab-separated tables per species:
  - Blast2GO export: description, GO, enzymes, InterPro
  - Arabidopsis top BLAST hit: hit statistics
  - TAIR ID mapping: Arabidopsis locus and description
- `cDNAs for Blast2GO annotaton/`: CDS FASTAs for the three species (X. elegans `ver20112026`, X. schlechteri `ver23102026`, X. viscosa `ver11082026`)
- `gff files/`: the same Blast2GO annotation in GFF form (no genome coordinates). **Not loaded**: it adds nothing beyond the tables.
- `Xhumilis/` is empty, so X. humilis is unchanged.

What the new release changes:
- GO terms change for about 86% of genes.
- X. schlechteri gets its first Arabidopsis mapping.
- About 4,100 junk X. elegans "homologues" disappear: "no blast hit" and "unplaced scaffold" entries stored as loci.

## Decisions (Oliver, 23 Dec 2026)
1. **Replace** the existing X. elegans and X. schlechteri annotations and Arabidopsis mappings with the new set (no merging).
2. **Four remodelled genes** (`Xele.ptg000008l.184`, `Xele.ptg000031l.152`, `Xele.ptg000055l.62`, `Xsch.v2.MJHO01000093.1.27`): the new `_NEW` models are much shorter defensin-like CDSs. Question sent to the PI. Until they answer, **keep the old models**, which carry the expression, DE and GRN data, and **add the `_NEW` models alongside** with the new annotation. The old models get no annotation, because they're not in the new release.
3. **Description:** keep `description` as the Arabidopsis top BLAST hit (current behaviour). Add the Blast2GO description as a new column, `blast2go_description`, which is off by default in the gene info page's column selector.
4. **Delete** the 22 X. schlechteri gene models replaced in October 2026. They're absent from the new release.

## Steps
1. **Migration** (new Alembic revision):
   - add `annotations.blast2go_description`
   - unique keys on `annotations(gene_id)`, `GO(go_id)`, `enzyme_codes(enzyme_code)` and `interpro(interpro_id)`. All four apply cleanly to the current data (the `GO`/`enzyme_codes`/`interpro` keys are HANDOVER_PLAN Phase 1 items).
2. **Rename 39 genes to the release's names.** Their sequences are identical, so expression, DE and GRN rows stay attached:
   - 30 X. elegans `…_NEW` → `…_1_NEW` (e.g. `Xele.ptg000002l.87_B_NEW` → `Xele.ptg000002l.87_1_B_NEW`)
   - 9 X. schlechteri `…_NEW3_p1` → `…_NEW3_P1`
3. **Add genes from the FASTAs** that aren't in the DB:
   - all 22,180 X. viscosa genes, as a new species
   - the 3 X. elegans and 1 X. schlechteri `_NEW` remodelled genes
4. **Delete** the 22 replaced X. schlechteri models (`DB.delete_genes_by_names`, which also removes their annotation, expression, DE and GRN rows).
5. **Replace the annotations** of each species with one new bulk loader, `database/annotation_loader.py`. In a single transaction per species, it:
   - deletes the species' annotations, their GO/enzyme/InterPro links and its Arabidopsis homologue links
   - loads the three tables:
     - `description`, `e_value`, `similarity`, `bit_score`, `alignment_length`, `positives` come from the Arabidopsis top hit (as now)
     - `blast2go_description`, GO, enzymes and InterPro come from the Blast2GO export
     - homologue locus and description come from the TAIR mapping
   - drops blank spreadsheet rows and treats `#N/A`, `0` and empty cells as missing
   - skips non-Arabidopsis loci (3 `ATAN-…` entries in X. schlechteri)
   - reports every gene in the files that isn't in the DB
   - finally removes GO/enzyme/InterPro/homologue rows that no annotation uses any more
6. **App:**
   - `blast2go_description` in `flatten_gene_annotation_data` and as an optional column on the gene info page
   - X. viscosa example gene IDs
   - Arabidopsis-availability text updated: X. elegans, X. schlechteri and X. viscosa now have homologues; X. humilis doesn't

   X. viscosa appears on the gene info page only, since it has no expression or GRN data. The expression and GRN pages only list species with data.
7. **Run** everything from `notebooks/2026-12-23_annotation_update.ipynb`: back up first, run on a DB copy, then on the real DB.

## Known leftovers
- X. viscosa `Xvis.ptg000029l.0108`: the FASTA has one gene, the tables have `…0108_A` and `…0108_B`. The gene is added from the FASTA, and its `_A`/`_B` annotation rows are reported as unmatched (ask the PI).
- 650 X. elegans genes from the 2024 gene set aren't in the new release (mostly a few contigs, e.g. `ptg000064l`, `ptg000085l`, `ptg000128c`; only 3 have expression data). They're left in place, with no annotation.
- The PI's answer on the four remodelled genes may mean moving or re-running their expression/GRN data later.

## Verification
- On a DB copy:
  - row counts for genes, annotations, GO links and homologues per species before and after
  - X. elegans and X. schlechteri expression, DE and GRN counts unchanged, except the 22 deleted X. schlechteri genes
  - no orphaned link rows
  - `PRAGMA integrity_check`
- Spot checks: `Xele.ptg000001l.2` shows the Arabidopsis-hit description (CPRD49) with Blast2GO description "GDSL esterase/lipase WDL1" and the new GO set. X. schlechteri Arabidopsis locus search returns genes.
- `uv run pytest`: new loader tests pass, and the older failures are unchanged.
- The gene info page for all four species, plus the expression and GRN pages, exercised with Streamlit `AppTest`.
