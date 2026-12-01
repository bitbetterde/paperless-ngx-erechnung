# SPDX-License-Identifier: GPL-3.0-only
"""End-to-end tests for ZUGFeRDParser."""

from __future__ import annotations

from pathlib import Path

import pytest

from paperless_ngx_erechnung.parsers import ZUGFeRDParser


# A real ZUGFeRD PDF is heavy to vendor; we build minimal hybrids at runtime.
pytest.importorskip("pikepdf")


@pytest.fixture
def zugferd_pdf(tmp_path: Path, cii_invoice_bytes: bytes) -> Path:
    """Build a minimal Factur-X-style hybrid PDF for tests."""
    import pikepdf  # noqa: PLC0415

    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    attachment = pikepdf.AttachedFileSpec(
        pdf,
        cii_invoice_bytes,
        filename="factur-x.xml",
        mime_type="text/xml",
        relationship=pikepdf.Name("/Alternative"),
    )
    pdf.attachments["factur-x.xml"] = attachment

    out = tmp_path / "zugferd.pdf"
    pdf.save(str(out))
    return out


@pytest.fixture
def plain_pdf(tmp_path: Path) -> Path:
    import pikepdf  # noqa: PLC0415

    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    out = tmp_path / "plain.pdf"
    pdf.save(str(out))
    return out


# --------------------------------------------------------------------------- #
# Registry contract
# --------------------------------------------------------------------------- #


def test_required_class_attributes_present() -> None:
    for attr in ("name", "version", "author", "url"):
        value = getattr(ZUGFeRDParser, attr)
        assert isinstance(value, str) and value


def test_supported_mime_types_is_pdf_only() -> None:
    assert ZUGFeRDParser.supported_mime_types() == {"application/pdf": ".pdf"}


def test_score_none_for_non_pdf_mime() -> None:
    assert ZUGFeRDParser.score("application/xml", "x.xml") is None


def test_score_none_for_plain_pdf(plain_pdf: Path) -> None:
    """ZUGFeRDParser must decline plain PDFs so the built-in path wins."""
    assert ZUGFeRDParser.score("application/pdf", "plain.pdf", plain_pdf) is None


def test_score_wins_for_zugferd_pdf(zugferd_pdf: Path) -> None:
    score = ZUGFeRDParser.score("application/pdf", "zugferd.pdf", zugferd_pdf)
    assert score is not None and score > 10


def test_properties() -> None:
    parser = ZUGFeRDParser()
    assert parser.can_produce_archive is True
    # Source already is a PDF the browser can render.
    assert parser.requires_pdf_rendition is False


# --------------------------------------------------------------------------- #
# Full parse() — needs only pikepdf + pypdfium2
# --------------------------------------------------------------------------- #


def test_parse_extracts_metadata_and_archive(zugferd_pdf: Path) -> None:
    with ZUGFeRDParser() as parser:
        parser.parse(zugferd_pdf, "application/pdf")

        archive = parser.get_archive_path()
        text = parser.get_text()
        date = parser.get_date()

        assert archive is not None and archive.is_file()
        # Archive is a byte-identical copy of the input.
        assert archive.read_bytes() == zugferd_pdf.read_bytes()

        assert text is not None
        assert "Invoice-Number: RR123456" in text
        assert "Currency: EUR" in text
        # Every field of the embedded XML is listed, not just the curated
        # ones, labelled with its EN 16931 business term ID.
        assert "BT-22 Invoice note (Bemerkung): Bemerkung 1" in text
        assert "BT-37 Seller city (Ort): [Seller city]" in text
        assert "BT-38 Seller post code (PLZ): 12345" in text
        # Fields without a BT ID are still listed by their XML path; fields
        # with one are not listed twice.
        assert (
            "ApplicableHeaderTradeSettlement/ApplicableTradeTax/TypeCode: VAT" in text
        )
        assert "ExchangedDocument/ID: RR123456" not in text
        assert date is not None and date.year == 2016


def test_parse_falls_back_to_xml_paths_without_bt_mapping(
    zugferd_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from paperless_ngx_erechnung import rendering  # noqa: PLC0415

    def broken(xml_bytes: bytes) -> bytes:
        raise RuntimeError("boom")

    monkeypatch.setattr(rendering, "normalize_to_xr", broken)
    with ZUGFeRDParser() as parser:
        parser.parse(zugferd_pdf, "application/pdf", produce_archive=False)
        text = parser.get_text()
        assert text is not None
        assert "BT-" not in text
        assert "ExchangedDocument/ID: RR123456" in text


def test_parse_without_archive_skips_copy(zugferd_pdf: Path) -> None:
    with ZUGFeRDParser() as parser:
        parser.parse(zugferd_pdf, "application/pdf", produce_archive=False)
        assert parser.get_archive_path() is None
        # The key-value block is still produced from the embedded XML.
        text = parser.get_text()
        assert text is not None and "Invoice-Number" in text


def test_extract_metadata(zugferd_pdf: Path) -> None:
    with ZUGFeRDParser() as parser:
        entries = parser.extract_metadata(zugferd_pdf, "application/pdf")

    keys = {e["key"] for e in entries}
    assert "invoice_number" in keys
    assert all(e["namespace"] == "urn:paperless-ngx-erechnung:zugferd" for e in entries)


def test_page_count(zugferd_pdf: Path) -> None:
    with ZUGFeRDParser() as parser:
        assert parser.get_page_count(zugferd_pdf, "application/pdf") == 1


def test_thumbnail(zugferd_pdf: Path) -> None:
    with ZUGFeRDParser() as parser:
        thumb = parser.get_thumbnail(zugferd_pdf, "application/pdf")
        assert thumb.is_file()
        assert thumb.read_bytes()[:4] == b"RIFF"


def test_parse_raises_for_missing_file(tmp_path: Path) -> None:
    from documents.parsers import ParseError  # provided by the test shim

    with ZUGFeRDParser() as parser, pytest.raises(ParseError):
        parser.parse(tmp_path / "missing.pdf", "application/pdf")


# --------------------------------------------------------------------------- #
# Rejected PDFs: score() declines them so the built-in PDF parser stores the
# file; parse() still explains why if it is ever called directly.
# --------------------------------------------------------------------------- #


def _pdf_with_attachment(path: Path, xml: bytes) -> Path:
    import pikepdf  # noqa: PLC0415

    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    pdf.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(
        pdf,
        xml,
        filename="factur-x.xml",
        mime_type="text/xml",
        relationship=pikepdf.Name("/Alternative"),
    )
    pdf.save(str(path))
    return path


def test_score_declines_pdf_with_broken_attachment(tmp_path: Path) -> None:
    """A spec-named attachment alone is not enough to claim the PDF."""
    out = _pdf_with_attachment(tmp_path / "stub.pdf", b"<root/>")
    assert ZUGFeRDParser.score("application/pdf", "stub.pdf", out) is None


def _cii_with_profile(cii_invoice_bytes: bytes, profile: str) -> bytes:
    """Return the CII sample with its guideline (profile) ID replaced."""
    import re  # noqa: PLC0415

    xml, count = re.subn(
        rb"(<ram:GuidelineSpecifiedDocumentContextParameter>\s*<ram:ID>)"
        rb".*?(</ram:ID>)",
        lambda m: m.group(1) + profile.encode() + m.group(2),
        cii_invoice_bytes,
        flags=re.DOTALL,
    )
    assert count == 1
    return xml


@pytest.mark.parametrize(
    "profile",
    [
        "urn:factur-x.eu:1p0:minimum",
        "urn:factur-x.eu:1p0:basicwl",
        "urn:zugferd.de:2p0:basicwl",
    ],
)
def test_score_declines_pdf_with_unaccepted_profile(
    tmp_path: Path,
    cii_invoice_bytes: bytes,
    profile: str,
) -> None:
    """MINIMUM and BASIC WL fall through to the built-in PDF parser."""
    xml = _cii_with_profile(cii_invoice_bytes, profile)
    out = _pdf_with_attachment(tmp_path / "sub.pdf", xml)
    assert ZUGFeRDParser.score("application/pdf", "sub.pdf", out) is None


@pytest.mark.parametrize(
    "profile",
    [
        "urn:cen.eu:en16931:2017#compliant#urn:factur-x.eu:1p0:basic",
        "urn:cen.eu:en16931:2017#compliant#urn:zugferd.de:2p0:basic",
    ],
)
def test_basic_profile_pdf_is_claimed_and_parsed(
    tmp_path: Path,
    cii_invoice_bytes: bytes,
    profile: str,
) -> None:
    """BASIC is a CIUS of EN 16931, i.e. a valid E-Rechnung."""
    xml = _cii_with_profile(cii_invoice_bytes, profile)
    out = _pdf_with_attachment(tmp_path / "basic.pdf", xml)
    assert ZUGFeRDParser.score("application/pdf", "basic.pdf", out) == 100

    with ZUGFeRDParser() as parser:
        parser.parse(out, "application/pdf")
        assert parser.get_archive_path() is not None
        assert parser.get_date() is not None
        assert profile in (parser.get_text() or "")


def test_parse_raises_for_stub_attachment(tmp_path: Path) -> None:
    from documents.parsers import ParseError  # provided by the test shim
    import pikepdf  # noqa: PLC0415

    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    pdf.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(
        pdf,
        b"<root/>",
        filename="factur-x.xml",
        mime_type="text/xml",
        relationship=pikepdf.Name("/Alternative"),
    )
    out = tmp_path / "stub.pdf"
    pdf.save(str(out))

    with ZUGFeRDParser() as parser, pytest.raises(ParseError) as excinfo:
        parser.parse(out, "application/pdf", produce_archive=False)
    msg = str(excinfo.value)
    assert "factur-x.xml" in msg
    assert "Unexpected XML root" in msg


def test_parse_raises_for_sub_en16931_attachment(tmp_path: Path) -> None:
    """A sub-EN16931 profile (MINIMUM) is declined with the URN in the message.

    The bare EN16931 URN is now accepted (COMFORT profile), so this exercises
    a genuinely non-conformant profile to confirm the failure still surfaces.
    """
    from documents.parsers import ParseError  # provided by the test shim
    import pikepdf  # noqa: PLC0415

    minimum_cii = (
        b'<?xml version="1.0"?>\n'
        b"<rsm:CrossIndustryInvoice\n"
        b'xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"\n'
        b'xmlns:ram="urn:un:unece:uncefact:data:standard:'
        b'ReusableAggregateBusinessInformationEntity:100">'
        b"<rsm:ExchangedDocumentContext>"
        b"<ram:GuidelineSpecifiedDocumentContextParameter>"
        b"<ram:ID>urn:factur-x.eu:1p0:minimum</ram:ID>"
        b"</ram:GuidelineSpecifiedDocumentContextParameter>"
        b"</rsm:ExchangedDocumentContext>"
        b"</rsm:CrossIndustryInvoice>"
    )

    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    pdf.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(
        pdf,
        minimum_cii,
        filename="factur-x.xml",
        mime_type="text/xml",
        relationship=pikepdf.Name("/Alternative"),
    )
    out = tmp_path / "minimum.pdf"
    pdf.save(str(out))

    with ZUGFeRDParser() as parser, pytest.raises(ParseError) as excinfo:
        parser.parse(out, "application/pdf", produce_archive=False)
    msg = str(excinfo.value)
    assert "urn:factur-x.eu:1p0:minimum" in msg
