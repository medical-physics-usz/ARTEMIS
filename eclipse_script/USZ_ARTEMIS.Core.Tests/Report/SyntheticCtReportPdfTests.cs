using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using USZ_ARTEMIS.Core.Report;
using Xunit;

namespace USZ_ARTEMIS.Core.Tests.Report;

public sealed class SyntheticCtReportPdfTests
{
    private static readonly DateTime Created = new DateTime(2026, 12, 14, 9, 15, 0);

    public SyntheticCtReportPdfTests()
    {
        CultureInfo.CurrentCulture = CultureInfo.InvariantCulture;
    }

    [Theory]
    [InlineData(0.0, false)]
    [InlineData(0.5, false)]
    [InlineData(0.501, true)]
    [InlineData(12.0, true)]
    [InlineData(double.NaN, true)]
    [InlineData(double.PositiveInfinity, true)]
    public void Flags_an_absolute_mu_difference_above_half_a_monitor_unit_or_not_a_number(double difference, bool flagged)
    {
        Assert.Equal(flagged, SyntheticCtReport.IsMuDifferenceFlagged(difference));
    }

    [Theory]
    [InlineData(-1.0, SyntheticCtHighlight.Pass)]
    [InlineData(0.0, SyntheticCtHighlight.Pass)]
    [InlineData(4.0, SyntheticCtHighlight.Pass)]
    [InlineData(-1.01, SyntheticCtHighlight.Fail)]
    [InlineData(4.01, SyntheticCtHighlight.Fail)]
    [InlineData(double.NaN, SyntheticCtHighlight.Fail)]
    public void Passes_a_ptv_dmean_difference_from_minus_one_to_four_inclusive(double difference, SyntheticCtHighlight expected)
    {
        Assert.Equal(expected, SyntheticCtReport.DmeanHighlight(difference));
    }

    [Fact]
    public void Writes_a_pdf_whose_cross_reference_table_points_at_every_object()
    {
        string pdf = Create(Sample());

        Assert.StartsWith("%PDF-1.4\n", pdf);
        Assert.EndsWith("%%EOF\n", pdf);
        int startXref = int.Parse(Regex.Match(pdf, @"startxref\n(\d+)\n").Groups[1].Value);
        Assert.StartsWith("xref\n", pdf.Substring(startXref));
        MatchCollection entries = Regex.Matches(pdf.Substring(startXref), @"(\d{10}) 00000 n ");
        Assert.NotEmpty(entries);
        for (int index = 0; index < entries.Count; index++)
        {
            int offset = int.Parse(entries[index].Groups[1].Value);
            Assert.StartsWith((index + 1) + " 0 obj\n", pdf.Substring(offset));
        }

        foreach (Match match in Regex.Matches(pdf, @"<< /Length (\d+) >>\nstream\n"))
        {
            int length = int.Parse(match.Groups[1].Value);
            Assert.StartsWith("\nendstream", pdf.Substring(match.Index + match.Length + length));
        }
    }

    [Fact]
    public void Puts_the_original_plan_on_page_one_and_the_water_override_and_table_on_page_two()
    {
        SyntheticCtReport report = Sample();
        List<string> pages = PageContents(Create(report));

        Assert.Equal(2, pages.Count);
        Assert.Contains(Literal(SyntheticCtReport.Title), pages[0]);
        foreach (string line in report.OriginalPlanLines)
            Assert.Contains(Literal(line), pages[0]);
        Assert.DoesNotContain(Literal(SyntheticCtReport.TableTitle), pages[0]);

        foreach (string line in report.WaterPlanLines.Concat(report.WaterPlanClosingLines))
            Assert.Contains(Literal(line), pages[1]);
        Assert.Contains(Literal(SyntheticCtReport.MuDifferenceLabel), pages[1]);
        Assert.Contains(Literal(report.MuDifference), pages[1]);
        Assert.Contains(Literal(SyntheticCtReport.TableTitle), pages[1]);
        foreach (string headerLine in HeaderLines())
            Assert.Contains(Literal(headerLine), pages[1]);
        foreach (string cell in report.Rows.SelectMany(row => row.Cells).Where(cell => cell.Length > 0))
            Assert.Contains(Literal(cell), pages[1]);
    }

    [Fact]
    public void Stores_the_title_and_creation_time_in_the_pdf_properties()
    {
        string pdf = Create(Sample());

        Assert.Contains("/Title (" + SyntheticCtReport.Title + ")", pdf);
        Assert.Contains("/CreationDate (D:20261214091500)", pdf);
    }

    [Fact]
    public void Prints_a_flagged_mu_difference_in_bold_red_and_an_unflagged_one_in_regular_black()
    {
        string flagged = Create(Sample(muDifference: "-3.250", muFlagged: true));
        string unflagged = Create(Sample(muDifference: "0.125", muFlagged: false));

        Assert.Matches(@"BT /F2 12 Tf 1 0 0 rg [\d.]+ [\d.]+ Td \(-3\.250\) Tj ET", flagged);
        Assert.Matches(@"BT /F1 12 Tf 0 0 0 rg [\d.]+ [\d.]+ Td \(0\.125\) Tj ET", unflagged);
        Assert.DoesNotContain("1 0 0 rg", unflagged);
    }

    [Fact]
    public void Fills_the_difference_cell_green_for_pass_red_for_fail_and_not_at_all_otherwise()
    {
        string pass = Create(Sample(dmeanHighlight: SyntheticCtHighlight.Pass));
        string fail = Create(Sample(dmeanHighlight: SyntheticCtHighlight.Fail));
        string none = Create(Sample(dmeanHighlight: SyntheticCtHighlight.None));

        // A 60 pt wide fill in the difference column (x = 25 + 480).
        Assert.Matches(@"0 0\.502 0 rg 505 [\d.]+ 60 [\d.]+ re f", pass);
        Assert.DoesNotContain("1 0 0 rg", pass);
        Assert.Matches(@"1 0 0 rg 505 [\d.]+ 60 [\d.]+ re f", fail);
        Assert.DoesNotContain("0 0.502 0 rg", fail);
        Assert.DoesNotContain("0 0.502 0 rg", none);
        Assert.DoesNotContain("1 0 0 rg", none);
    }

    [Fact]
    public void Continues_a_long_table_on_new_pages_with_its_title_and_header_rows_repeated()
    {
        var rows = Enumerable.Range(1, 80)
            .Select(index => new SyntheticCtRow("Organ" + index, "Priority 1", "D50% < 20 Gy",
                "12.34", "12.40", "0.49"))
            .ToList();
        List<string> pages = PageContents(Create(Sample(rows: rows)));

        Assert.True(pages.Count >= 4);
        foreach (string page in pages.Skip(1))
        {
            Assert.Contains(Literal(SyntheticCtReport.TableTitle), page);
            foreach (string headerLine in HeaderLines())
                Assert.Contains(Literal(headerLine), page);
        }
        string all = string.Concat(pages);
        foreach (int index in new[] { 1, 40, 80 })
            Assert.Single(Regex.Matches(all, Regex.Escape(Literal("Organ" + index))));
    }

    [Fact]
    public void Wraps_a_long_objective_within_its_column_without_losing_words()
    {
        const string objective = "Mean dose to the contralateral parotid gland below 26 Gy";
        string pdf = Create(Sample(rows: new[]
        {
            new SyntheticCtRow("Parotid_L", "Priority 2", objective, "20.00", "20.10", "0.50")
        }));

        List<string> lines = PlanComparisonPdf.Wrap(objective, 136, 12);
        Assert.True(lines.Count > 1);
        foreach (string line in lines)
            Assert.Contains(Literal(line), pdf);
        Assert.Equal(objective, string.Join(" ", lines));
    }

    [Fact]
    public void Encodes_text_outside_ascii_as_windows_1252()
    {
        byte[] bytes = SyntheticCtReportPdf.Create(
            Sample(originalPlanLines: new[] { "Patient Name : Zürich Ω" }), Created);

        Assert.All(bytes, b => Assert.True(b < 128));
        Assert.Contains(@"(Patient Name : Z\374rich ?)", Encoding.ASCII.GetString(bytes));
    }

    [Fact]
    public void Rejects_missing_contents()
    {
        Assert.Throws<ArgumentNullException>(() => SyntheticCtReportPdf.Create(null!, Created));
        Assert.Throws<ArgumentNullException>(() => new SyntheticCtReport(
            null!, Array.Empty<string>(), "0", false, Array.Empty<string>(), Array.Empty<SyntheticCtRow>()));
        Assert.Throws<ArgumentNullException>(() => new SyntheticCtReport(
            Array.Empty<string>(), Array.Empty<string>(), "0", false, Array.Empty<string>(), null!));
        Assert.Throws<ArgumentException>(() => new SyntheticCtReport(
            Array.Empty<string>(), Array.Empty<string>(), "0", false, Array.Empty<string>(),
            new SyntheticCtRow[] { null! }));
    }

    private static SyntheticCtReport Sample(
        IEnumerable<string>? originalPlanLines = null,
        string muDifference = "0.250",
        bool muFlagged = false,
        SyntheticCtHighlight dmeanHighlight = SyntheticCtHighlight.Pass,
        IEnumerable<SyntheticCtRow>? rows = null)
    {
        originalPlanLines ??= new[]
        {
            "Date : 2026-12-14 09:15", "Patient ID : TEST-001", "Patient Name : Test^Patient",
            "Course : C1", "Plan : P1", "Total MU : 512.000", "Normalization Value : 100.0",
            "Plan normalization: 100% covers 50% of target volume"
        };
        var waterPlanLines = new[]
        {
            "Date : 2026-12-14 09:15", "Patient ID : TEST-001", "Course Water Override : QA_C1",
            "Plan Water Override : QW1", "Total MU Water Override : 511.750"
        };
        var closingLines = new[] { "Normalization Value Water Override : 100.0", "Plan normalization (water)" };
        rows ??= new[]
        {
            new SyntheticCtRow("PTV1", "", "Dmean [%]", "100.10", "100.90", "0.80", dmeanHighlight),
            new SyntheticCtRow("PTV1", "", "Dmax [%]", "105.00", "105.60", "0.60"),
            new SyntheticCtRow("SpinalCord", "Priority 1", "Dmax < 45 Gy", "38.20", "38.40", "0.52")
        };
        return new SyntheticCtReport(originalPlanLines, waterPlanLines, muDifference, muFlagged, closingLines, rows);
    }

    private static string Create(SyntheticCtReport report) =>
        Encoding.ASCII.GetString(SyntheticCtReportPdf.Create(report, Created));

    /// <summary>The header cells as printed: wrapped to the column widths of 100, 100, 140, 70, 70 and 60 pt.</summary>
    private static IEnumerable<string> HeaderLines()
    {
        double[] widths = { 100, 100, 140, 70, 70, 60 };
        List<string> lines = SyntheticCtReport.TableHeaders
            .SelectMany((header, column) => PlanComparisonPdf.Wrap(header, widths[column] - 4, 12))
            .ToList();
        // The two narrow value columns and the difference column wrap their headers.
        Assert.Contains("QW", lines);
        Assert.Contains("[%]", lines);
        return lines;
    }

    /// <summary>The content stream of every page, in page order.</summary>
    private static List<string> PageContents(string pdf) =>
        Regex.Matches(pdf, @"<< /Length (\d+) >>\nstream\n")
            .Select(match => pdf.Substring(match.Index + match.Length, int.Parse(match.Groups[1].Value)))
            .ToList();

    /// <summary>A PDF literal string as SimplePdf writes it (ASCII text only).</summary>
    private static string Literal(string text) =>
        "(" + text.Replace(@"\", @"\\").Replace("(", @"\(").Replace(")", @"\)") + ")";
}
