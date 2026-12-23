"""
Tests for database/annotation_loader.py, using small tables with the same quirks as the real Blast2GO release
(blank spreadsheet rows, #N/A / 0 placeholders, inconsistent column names, non-Arabidopsis loci).
"""
import pytest

import database.annotation_loader as loader
import database.models as models

BLAST2GO = (
    "\tTags\tSeqName\t#Hits\tLength\tDescription\te-Value\tsim mean\t#GO\tGO IDs\tGO Names\t"
    "Enzyme Codes\tEnzyme Names\tInterPro IDs\tInterPro GO IDs\tInterPro GO Names\n"
    "true\t[BLASTED]\tXe.1\t5\t600\tGDSL esterase WDL1\t1E-10\t70\t2\tF:GO:0016788; C:GO:0005783\t"
    "F:hydrolase activity; C:endoplasmic reticulum\tEC:3.1\tActing on ester bonds\tIPR013830 (PFAM); IPR036514 (GENE3D)\tno GO terms\tno GO terms\n"
    "true\t[BLASTED]\tXe.2\t5\t300\tDefensin-like protein\t1E-5\t60\t1\tP:GO:0006952\tP:defense response\t\t\t\tno GO terms\tno GO terms\n"
    "true\t[BLASTED]\tXe.unknown\t1\t100\tNot in DB\t1E-5\t60\t0\t\t\t\t\t\tno GO terms\tno GO terms\n"
)
TOPBLAST = (
    "Sequence name\tSequence desc.\tSequence length\tHit desc.\tHit ACC\tE-Value\tSimilarity\tBit-Score\t"
    "Alignment length\tPositives\tIdentity\tTotal Score\tQuery Cover\n"
    "Xe.1\tGDSL esterase CPRD49\t600\tQ9SRM5.1 GDSL [Arabidopsis thaliana]\tQ9SRM5\t0\t78.5\t272.0\t205\t161\t63\t272\t85\n"
    "Xe.2\t-\t300\tNo Blast Hit\t\t\t\t\t\t\t\t\t\n"
)
TAIR = (
    "Sequence name\tSequence desc.\tHit ACC\tTAIR \tTAIR gene name\tTAIR gene synonym\tTAIR gene description\n"
    "Xe.1\tGDSL esterase\tQ9SRM5\tAT3G11210\tCPRD49\t0\tSGNH hydrolase-type esterase \n"
    "Xe.2\tDefensin\tVYS1\tATAN-3G62430.1\t#N/A\t#N/A\t#N/A\n"
    "\t\t\t\t\t\t\n"
    "\t\t\t#N/A\t\t\t#N/A\n"
)


@pytest.fixture
def release(tmp_path):
    paths = {}
    for name, content in [("blast2go", BLAST2GO), ("topblast", TOPBLAST), ("tair", TAIR)]:
        path = tmp_path / f"{name}.txt"
        path.write_text(content)
        paths[name] = str(path)
    return paths


@pytest.fixture
def loaded_db(db_instance):
    """X. elegans genes with an old annotation (to be replaced) and an X. humilis gene (to be left alone)."""
    session = db_instance.session
    xe = models.Species(name="X. elegans")
    xh = models.Species(name="X. humilis")
    xe1 = models.Gene(gene_name="Xe.1", species=xe)
    xe2 = models.Gene(gene_name="Xe.2", species=xe)
    xh1 = models.Gene(gene_name="Xh.1", species=xh)
    old_go = models.GO(go_id="P:GO:0000001", go_branch="P", go_name="P:old term")
    shared_go = models.GO(go_id="C:GO:0005783", go_branch="C", go_name="C:endoplasmic reticulum")
    junk = models.ArabidopsisHomologue(a_thaliana_locus="no blast hit")
    session.add_all([
        models.Annotation(gene=xe1, description="old description", go_ids=[old_go]),
        models.Annotation(gene=xh1, description="humilis description", go_ids=[shared_go]),
    ])
    xe2.arabidopsis_homologues.append(junk)
    session.add_all([xe2])
    session.commit()
    return db_instance


def _annotation(db, gene_name):
    db.session.expire_all()
    return db.session.query(models.Annotation).join(models.Gene).filter(models.Gene.gene_name == gene_name).one()


def test_replaces_annotations_with_new_release(loaded_db, release):
    report = loader.replace_species_annotations("X. elegans", release["blast2go"], release["topblast"], release["tair"])

    xe1 = _annotation(loaded_db, "Xe.1")
    assert xe1.description == "GDSL esterase CPRD49"          # Arabidopsis top hit
    assert xe1.blast2go_description == "GDSL esterase WDL1"   # Blast2GO best hit
    assert xe1.e_value == 0                                    # a real E-value of 0 is kept
    assert xe1.alignment_length == 205
    assert sorted(go.go_id for go in xe1.go_ids) == ["C:GO:0005783", "F:GO:0016788"]
    assert [ec.enzyme_code for ec in xe1.enzyme_codes] == ["EC:3.1"]
    assert sorted(i.interpro_id for i in xe1.interpro_ids) == ["IPR013830 (PFAM)", "IPR036514 (GENE3D)"]

    xe2 = _annotation(loaded_db, "Xe.2")
    assert xe2.description == "-" and xe2.e_value is None
    assert [go.go_name for go in xe2.go_ids] == ["P:defense response"]

    assert report["annotations_added"] == 2
    assert report["genes_not_in_db"] == ["Xe.unknown"]


def test_homologues_from_tair_mapping(loaded_db, release):
    report = loader.replace_species_annotations("X. elegans", release["blast2go"], release["topblast"], release["tair"])
    session = loaded_db.session
    session.expire_all()

    xe1 = session.query(models.Gene).filter_by(gene_name="Xe.1").one()
    assert [(h.a_thaliana_locus, h.a_thaliana_common_name) for h in xe1.arabidopsis_homologues] == [
        ("AT3G11210", "SGNH hydrolase-type esterase")]
    # ATAN-... is not an Arabidopsis locus; the old "no blast hit" pseudo-locus is gone
    xe2 = session.query(models.Gene).filter_by(gene_name="Xe.2").one()
    assert xe2.arabidopsis_homologues == []
    assert report["skipped_loci"] == [("Xe.2", "ATAN-3G62430.1")]
    assert session.query(models.ArabidopsisHomologue).filter_by(a_thaliana_locus="no blast hit").count() == 0


def test_other_species_and_orphans(loaded_db, release):
    loader.replace_species_annotations("X. elegans", release["blast2go"], release["topblast"], release["tair"])
    session = loaded_db.session
    session.expire_all()

    # X. humilis untouched, and the GO term it shares with the new release is reused, not duplicated
    xh1 = _annotation(loaded_db, "Xh.1")
    assert xh1.description == "humilis description"
    assert [go.go_id for go in xh1.go_ids] == ["C:GO:0005783"]
    assert session.query(models.GO).filter_by(go_id="C:GO:0005783").count() == 1
    # the old X. elegans-only GO term is no longer used by any gene, so it is removed
    assert session.query(models.GO).filter_by(go_id="P:GO:0000001").count() == 0


def test_dry_run_changes_nothing(loaded_db, release):
    report = loader.replace_species_annotations("X. elegans", release["blast2go"], release["topblast"], release["tair"], dry_run=True)
    assert report["annotations_added"] == 2
    assert _annotation(loaded_db, "Xe.1").description == "old description"


def test_rename_genes_keeps_gene_id(loaded_db):
    gene_id = loaded_db.session.query(models.Gene).filter_by(gene_name="Xe.1").one().id
    loader.rename_genes({"Xe.1": "Xe.1_1_NEW"})
    loaded_db.session.expire_all()
    assert loaded_db.session.query(models.Gene).filter_by(gene_name="Xe.1_1_NEW").one().id == gene_id

    with pytest.raises(ValueError):
        loader.rename_genes({"Xe.2": "Xe.1_1_NEW"})  # new name already taken


def test_add_genes_from_fasta(loaded_db, tmp_path):
    fasta = tmp_path / "cds.fasta"
    fasta.write_text(">Xv.1\nATGAAA\n>Xv.2\nATGCCC\n")
    assert loader.add_genes_from_fasta(str(fasta), "X. viscosa") == ["Xv.1", "Xv.2"]
    assert loader.add_genes_from_fasta(str(fasta), "X. viscosa") == []  # already there

    loaded_db.session.expire_all()
    gene = loaded_db.session.query(models.Gene).filter_by(gene_name="Xv.2").one()
    assert gene.species.name == "X. viscosa" and gene.coding_sequence == "ATGCCC"
