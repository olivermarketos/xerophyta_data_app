"""
Load a Blast2GO annotation release for one species, replacing that species' existing annotations.

A release has three tab-separated tables per species (see docs/ANNOTATION_UPDATE_PLAN.md):
    - Blast2GO export:            SeqName, Description, GO IDs, GO Names, Enzyme Codes, Enzyme Names, InterPro IDs, ...
    - Arabidopsis top BLAST hit:  Sequence name, Sequence desc., E-Value, Similarity, Bit-Score, Alignment length, Positives, ...
    - TAIR ID mapping:            Sequence name, ..., TAIR / TAIR ID (locus), ... gene description
"""
import re

import pandas as pd
from Bio import SeqIO
from sqlalchemy import delete, select, update, insert

import database.db as db
import database.models as models

# spreadsheet placeholders for "no value"
MISSING_VALUES = {"", "-", "#N/A", "0"}
ARABIDOPSIS_LOCUS = re.compile(r"^AT[1-5CM]G\d+$")

annotations = models.Annotation.__table__
genes = models.Gene.__table__
go_terms = models.GO.__table__
enzyme_codes = models.EnzymeCode.__table__
interpro = models.InterPro.__table__
homologues = models.ArabidopsisHomologue.__table__
annotations_go = models.annotations_go
annotations_enzyme_codes = models.annotations_enzyme_codes
annotations_interpro = models.annotations_interpro
gene_homologue_association = models.gene_homologue_association


def read_table(path):
    """Read a tab-separated Blast2GO/Excel table as strings, dropping blank spreadsheet rows."""
    df = pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False)
    df.columns = [c.strip() for c in df.columns]
    name_column = "SeqName" if "SeqName" in df.columns else "Sequence name"
    df[name_column] = df[name_column].str.strip()
    return df[df[name_column] != ""].rename(columns={name_column: "gene_name"})


def _value(value):
    value = value.strip()
    return None if value in MISSING_VALUES else value


def _number(value, cast=float):
    # "0" is a real value here (e.g. an E-value of 0 for a very strong hit)
    value = value.strip()
    return cast(float(value)) if value not in ("", "-", "#N/A") else None


def _split(value):
    """Split a Blast2GO "; "-separated list."""
    value = value.strip()
    if value in MISSING_VALUES or value == "no GO terms":
        return []
    return [item.strip() for item in value.split(";") if item.strip()]


def _column(df, *names):
    """Return the first column of df whose lower-cased name is in names (the tables name columns inconsistently)."""
    for column in df.columns:
        if column.lower() in names:
            return column
    raise KeyError(f"None of the columns {names} found in {list(df.columns)}")


def rename_genes(mapping):
    """
    Rename genes, keeping their id so expression, DEG and GRN rows stay attached.

    Parameters:
        mapping (dict): {old gene name: new gene name}
    """
    database = db.DB()
    existing = {name for (name,) in database.session.execute(
        select(genes.c.gene_name).where(genes.c.gene_name.in_(list(mapping) + list(mapping.values()))))}
    missing = sorted(set(mapping) - existing)
    clashes = sorted(set(mapping.values()) & existing)
    if missing or clashes:
        raise ValueError(f"Can't rename: not in DB {missing}, new name already in DB {clashes}")

    for old, new in mapping.items():
        database.session.execute(update(genes).where(genes.c.gene_name == old).values(gene_name=new))
    database.session.commit()
    print(f"Renamed {len(mapping)} genes")


def add_genes_from_fasta(fasta_file, species_name):
    """
    Add the genes in a CDS FASTA that aren't in the DB yet (bulk insert). Creates the species if needed.
    Existing genes are left unchanged.

    Returns:
        list: names of the genes added
    """
    database = db.DB()
    species_id = database.add_species(species_name).id
    records = {r.id: str(r.seq) for r in SeqIO.parse(fasta_file, "fasta")}

    existing = set()
    names = list(records)
    for i in range(0, len(names), 900):  # stay under SQLite's variable limit
        existing |= {n for (n,) in database.session.execute(
            select(genes.c.gene_name).where(genes.c.gene_name.in_(names[i:i + 900])))}

    new = [name for name in names if name not in existing]
    if new:
        database.session.execute(insert(genes), [
            {"gene_name": name, "species_id": species_id, "coding_sequence": records[name]} for name in new
        ])
        database.session.commit()
    print(f"{species_name}: {len(records)} sequences, {len(new)} genes added, {len(existing)} already in the DB")
    return new


def replace_species_annotations(species_name, blast2go_file, topblast_file, tair_file, dry_run=False):
    """
    Replace a species' annotations (with GO / enzyme / InterPro links) and Arabidopsis homologue links
    with a new Blast2GO release, in one transaction.

    - description, e_value, similarity, bit_score, alignment_length, positives: Arabidopsis top BLAST hit
    - blast2go_description, GO terms, enzyme codes, InterPro IDs: Blast2GO export
    - Arabidopsis homologue (locus, description): TAIR ID mapping

    Genes in the files that aren't in the DB are skipped and listed in the report.
    GO terms, enzyme codes, InterPro IDs and homologues no longer used by any gene are removed.

    Parameters:
        dry_run (bool): run everything, report, then roll back

    Returns:
        dict: report of what was (or would be) loaded and skipped
    """
    blast2go = read_table(blast2go_file)
    topblast = read_table(topblast_file)
    tair = read_table(tair_file)

    database = db.DB()
    species = database.get_species_by_name(species_name)
    if species is None:
        raise ValueError(f"Species '{species_name}' not in the database")

    report = {"species": species_name, "dry_run": dry_run}
    with database.engine.connect() as conn:
        transaction = conn.begin()
        try:
            gene_ids = dict(conn.execute(select(genes.c.gene_name, genes.c.id).where(genes.c.species_id == species.id)).all())
            species_genes = select(genes.c.id).where(genes.c.species_id == species.id)
            species_annotations = select(annotations.c.id).where(annotations.c.gene_id.in_(species_genes))

            # 1. remove the species' current annotation data
            for link_table in (annotations_go, annotations_enzyme_codes, annotations_interpro):
                conn.execute(delete(link_table).where(link_table.c.annotation_id.in_(species_annotations)))
            report["annotations_removed"] = conn.execute(delete(annotations).where(annotations.c.gene_id.in_(species_genes))).rowcount
            report["homologue_links_removed"] = conn.execute(
                delete(gene_homologue_association).where(gene_homologue_association.c.gene_id.in_(species_genes))).rowcount

            # 2. annotations: Arabidopsis top hit + Blast2GO description
            file_genes = set(topblast.gene_name) | set(blast2go.gene_name) | set(tair.gene_name)
            report["genes_in_files"] = len(file_genes)
            report["genes_not_in_db"] = sorted(file_genes - set(gene_ids))

            rows = {}
            for _, r in topblast.iterrows():
                if r.gene_name in gene_ids:
                    rows[r.gene_name] = {
                        "gene_id": gene_ids[r.gene_name],
                        "description": r["Sequence desc."].strip() or None,
                        "e_value": _number(r["E-Value"]),
                        "similarity": _number(r["Similarity"]),
                        "bit_score": _number(r["Bit-Score"]),
                        "alignment_length": _number(r["Alignment length"], int),
                        "positives": _number(r["Positives"], int),
                        "blast2go_description": None,
                    }
            for _, r in blast2go.iterrows():
                if r.gene_name in gene_ids:
                    row = rows.setdefault(r.gene_name, {
                        "gene_id": gene_ids[r.gene_name], "description": None, "e_value": None, "similarity": None,
                        "bit_score": None, "alignment_length": None, "positives": None,
                    })
                    row["blast2go_description"] = _value(r["Description"])
            if rows:
                conn.execute(insert(annotations), list(rows.values()))
            report["annotations_added"] = len(rows)
            annotation_ids = dict(conn.execute(select(annotations.c.gene_id, annotations.c.id).where(annotations.c.gene_id.in_(species_genes))).all())

            # 3. GO terms, enzyme codes, InterPro IDs from the Blast2GO export
            go_rows, ec_rows, ipr_rows = {}, {}, {}
            go_links, ec_links, ipr_links = set(), set(), set()
            report["go_name_count_mismatch"] = []
            for _, r in blast2go.iterrows():
                if r.gene_name not in gene_ids:
                    continue
                annotation_id = annotation_ids[gene_ids[r.gene_name]]

                go_ids, go_names = _split(r["GO IDs"]), _split(r["GO Names"])
                if len(go_ids) != len(go_names):
                    report["go_name_count_mismatch"].append(r.gene_name)
                    go_names = [None] * len(go_ids)
                for go_id, go_name in zip(go_ids, go_names):
                    go_rows.setdefault(go_id, {"go_id": go_id, "go_branch": go_id.split(":")[0], "go_name": go_name})
                    go_links.add((annotation_id, go_id))

                codes, names = _split(r["Enzyme Codes"]), _split(r["Enzyme Names"])
                if len(codes) != len(names):
                    names = [None] * len(codes)
                for code, name in zip(codes, names):
                    ec_rows.setdefault(code, {"enzyme_code": code, "enzyme_name": name})
                    ec_links.add((annotation_id, code))

                for interpro_id in _split(r["InterPro IDs"]):
                    ipr_rows.setdefault(interpro_id, {"interpro_id": interpro_id})
                    ipr_links.add((annotation_id, interpro_id))

            for table, key, new_rows, links, link_table, link_column, report_key in [
                (go_terms, "go_id", go_rows, go_links, annotations_go, "go_id", "go"),
                (enzyme_codes, "enzyme_code", ec_rows, ec_links, annotations_enzyme_codes, "enzyme_code_id", "enzyme_codes"),
                (interpro, "interpro_id", ipr_rows, ipr_links, annotations_interpro, "interpro_id", "interpro"),
            ]:
                existing = dict(conn.execute(select(table.c[key], table.c.id)).all())
                to_add = [row for value, row in new_rows.items() if value not in existing]
                if to_add:
                    conn.execute(insert(table), to_add)
                    existing = dict(conn.execute(select(table.c[key], table.c.id)).all())
                if links:
                    conn.execute(insert(link_table), [
                        {"annotation_id": annotation_id, link_column: existing[value]} for annotation_id, value in links
                    ])
                report[f"{report_key}_new_terms"] = len(to_add)
                report[f"{report_key}_links"] = len(links)

            # 4. Arabidopsis homologues from the TAIR mapping
            locus_column = _column(tair, "tair", "tair id")
            description_column = next(c for c in tair.columns if c.lower().endswith("gene description"))
            # drop homologues nobody uses any more first, so stale loci (e.g. "no blast hit") are not reused
            orphans_removed = _remove_orphans(conn)
            existing = {locus.upper(): (hid, locus) for hid, locus in conn.execute(select(homologues.c.id, homologues.c.a_thaliana_locus)) if locus}

            loci, homologue_links, report["skipped_loci"] = {}, set(), []
            for _, r in tair.iterrows():
                locus = (_value(r[locus_column]) or "").upper()
                if r.gene_name not in gene_ids or not locus:
                    continue
                if not ARABIDOPSIS_LOCUS.match(locus):
                    report["skipped_loci"].append((r.gene_name, locus))
                    continue
                loci.setdefault(locus, _value(r[description_column]))
                homologue_links.add((gene_ids[r.gene_name], locus))

            to_add = [{"a_thaliana_locus": locus, "a_thaliana_common_name": name} for locus, name in loci.items() if locus not in existing]
            if to_add:
                conn.execute(insert(homologues), to_add)
            for locus, name in loci.items():
                if locus in existing and name:  # loci shared with another species: use the newest description
                    conn.execute(update(homologues).where(homologues.c.id == existing[locus][0]).values(a_thaliana_common_name=name))
            homologue_ids = {locus.upper(): hid for hid, locus in conn.execute(select(homologues.c.id, homologues.c.a_thaliana_locus)) if locus}
            if homologue_links:
                conn.execute(insert(gene_homologue_association), [
                    {"gene_id": gene_id, "homologue_id": homologue_ids[locus]} for gene_id, locus in homologue_links
                ])
            report["homologues_new"] = len(to_add)
            report["homologue_links"] = len(homologue_links)

            # 5. remove GO / enzyme / InterPro rows nobody uses any more
            for name, count in _remove_orphans(conn).items():
                orphans_removed[name] += count
            report["unused_terms_removed"] = orphans_removed
        except Exception:
            transaction.rollback()
            raise

        if dry_run:
            transaction.rollback()
        else:
            transaction.commit()

    return report


def _remove_orphans(conn):
    removed = {}
    for name, table, link_table, link_column in [
        ("go", go_terms, annotations_go, "go_id"),
        ("enzyme_codes", enzyme_codes, annotations_enzyme_codes, "enzyme_code_id"),
        ("interpro", interpro, annotations_interpro, "interpro_id"),
        ("homologues", homologues, gene_homologue_association, "homologue_id"),
    ]:
        removed[name] = conn.execute(delete(table).where(table.c.id.not_in(select(link_table.c[link_column])))).rowcount
    return removed


def print_report(report):
    print(f"--- {report['species']}{' (DRY RUN, nothing written)' if report['dry_run'] else ''} ---")
    for key, value in report.items():
        if key in ("species", "dry_run"):
            continue
        if isinstance(value, list):
            print(f"{key}: {len(value)}" + (f"  {value[:10]}{' ...' if len(value) > 10 else ''}" if value else ""))
        else:
            print(f"{key}: {value}")
