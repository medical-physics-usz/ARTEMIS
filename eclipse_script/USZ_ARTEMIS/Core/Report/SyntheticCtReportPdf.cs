using System;
using System.Collections.Generic;
using System.Linq;
using USZ_ARTEMIS.Core.Pdf;

namespace USZ_ARTEMIS.Core.Report
{
    /// <summary>
    /// The sCT PSQA report as an A4 PDF, written with <see cref="SimplePdf"/>. It keeps the layout of the former
    /// iTextSharp report: 12 pt Helvetica lines, the original plan on page 1, the water override plan and the bordered
    /// comparison table from page 2. The table's title and header rows are repeated when it continues on a new page.
    /// Text is WinAnsi: characters outside Windows-1252 are printed as '?'.
    /// </summary>
    public static class SyntheticCtReportPdf
    {
        private const double SideMargin = 25;
        private const double TopMargin = 30;
        private const double BottomMargin = 30;
        private const double TitleSize = 14;
        private const double BodySize = 12;
        private const double BodyLeading = 18;
        private const double CellPadding = 2;
        private const double CellLeading = 14;
        private const double CellBorder = 0.5;

        /// <summary>Column widths of the comparison table in points; 540 in total.</summary>
        internal static readonly double[] ColumnWidths = { 100, 100, 140, 70, 70, 60 };

        internal static readonly PdfColor Black = new PdfColor(0, 0, 0);
        internal static readonly PdfColor Red = new PdfColor(1, 0, 0);
        internal static readonly PdfColor PassFill = PdfColor.FromRgb(0, 128, 0);
        internal static readonly PdfColor FailFill = PdfColor.FromRgb(255, 0, 0);

        public static byte[] Create(SyntheticCtReport report, DateTime created)
        {
            if (report == null)
                throw new ArgumentNullException(nameof(report));

            var layout = new Layout(new SimplePdf());
            layout.Centered(SyntheticCtReport.Title, TitleSize, true);
            layout.Paragraph("");
            foreach (string line in report.OriginalPlanLines)
                layout.Paragraph(line);

            layout.NewPage();
            foreach (string line in report.WaterPlanLines)
                layout.Paragraph(line);
            layout.LabelledValue(SyntheticCtReport.MuDifferenceLabel, report.MuDifference, report.MuDifferenceFlagged);
            foreach (string line in report.WaterPlanClosingLines)
                layout.Paragraph(line);
            layout.Paragraph("");
            layout.Table(report.Rows);

            return layout.Pdf.ToBytes(SyntheticCtReport.Title, created);
        }

        private sealed class Layout
        {
            private int page;
            private double top;

            public Layout(SimplePdf pdf)
            {
                Pdf = pdf;
                NewPage();
            }

            public SimplePdf Pdf { get; }

            private double ContentWidth => Pdf.PageWidth - 2 * SideMargin;

            private double BottomLimit => Pdf.PageHeight - BottomMargin;

            public void NewPage()
            {
                page = Pdf.AddPage();
                top = TopMargin;
            }

            /// <summary>Starts a new page unless <paramref name="height"/> still fits, or the page is empty.</summary>
            private void KeepTogether(double height)
            {
                if (top + height > BottomLimit && top > TopMargin)
                    NewPage();
            }

            public void Centered(string text, double fontSize, bool bold)
            {
                foreach (string line in PlanComparisonPdf.Wrap(text, ContentWidth, fontSize, bold))
                {
                    double leading = fontSize * 1.5;
                    KeepTogether(leading);
                    double x = SideMargin + (ContentWidth - SimplePdf.TextWidth(line, fontSize, bold)) / 2;
                    Pdf.Text(page, x, top + fontSize, fontSize, Black, line, bold);
                    top += leading;
                }
            }

            public void Paragraph(string text)
            {
                foreach (string line in PlanComparisonPdf.Wrap(text, ContentWidth, BodySize))
                {
                    KeepTogether(BodyLeading);
                    Pdf.Text(page, SideMargin, top + BodySize, BodySize, Black, line);
                    top += BodyLeading;
                }
            }

            /// <summary>A label followed by a value on the same line; a flagged value is bold red.</summary>
            public void LabelledValue(string label, string value, bool flagged)
            {
                double labelWidth = SimplePdf.TextWidth(label, BodySize);
                if (labelWidth + SimplePdf.TextWidth(value, BodySize, flagged) > ContentWidth)
                {
                    // Too long for one line: keep the value on a line of its own so it stays highlighted.
                    Paragraph(label);
                    labelWidth = 0;
                    label = "";
                }

                KeepTogether(BodyLeading);
                double baseline = top + BodySize;
                Pdf.Text(page, SideMargin, baseline, BodySize, Black, label);
                Pdf.Text(page, SideMargin + labelWidth, baseline, BodySize, flagged ? Red : Black, value, flagged);
                top += BodyLeading;
            }

            /// <summary>
            /// The bordered comparison table: a title row spanning all columns, the header row and one row per entry.
            /// Cell text wraps within its column. The difference cell is filled by the row's highlight.
            /// </summary>
            public void Table(IReadOnlyList<SyntheticCtRow> rows)
            {
                double tableWidth = ColumnWidths.Sum();
                List<string>[] headerLines = Wrapped(SyntheticCtReport.TableHeaders);
                List<string> titleLines = PlanComparisonPdf.Wrap(
                    SyntheticCtReport.TableTitle, tableWidth - 2 * CellPadding, BodySize);
                double headingHeight = RowHeight(titleLines.Count) + RowHeight(headerLines.Max(lines => lines.Count));

                List<string>[][] rowLines = rows.Select(row => Wrapped(row.Cells)).ToArray();
                double firstRowHeight = rowLines.Length == 0 ? 0 : RowHeight(rowLines[0].Max(lines => lines.Count));
                KeepTogether(headingHeight + firstRowHeight);
                Heading(titleLines, headerLines, tableWidth);

                for (int index = 0; index < rows.Count; index++)
                {
                    double height = RowHeight(rowLines[index].Max(lines => lines.Count));
                    if (top + height > BottomLimit)
                    {
                        NewPage();
                        Heading(titleLines, headerLines, tableWidth);
                    }

                    double left = SideMargin;
                    for (int column = 0; column < ColumnWidths.Length; column++)
                    {
                        PdfColor? fill = column == ColumnWidths.Length - 1 ? Fill(rows[index].Highlight) : null;
                        Cell(left, ColumnWidths[column], height, rowLines[index][column], fill, false);
                        left += ColumnWidths[column];
                    }
                    top += height;
                }
            }

            private void Heading(List<string> titleLines, List<string>[] headerLines, double tableWidth)
            {
                double titleHeight = RowHeight(titleLines.Count);
                Cell(SideMargin, tableWidth, titleHeight, titleLines, null, true);
                top += titleHeight;

                double headerHeight = RowHeight(headerLines.Max(lines => lines.Count));
                double left = SideMargin;
                for (int column = 0; column < ColumnWidths.Length; column++)
                {
                    Cell(left, ColumnWidths[column], headerHeight, headerLines[column], null, false);
                    left += ColumnWidths[column];
                }
                top += headerHeight;
            }

            private void Cell(double left, double width, double height, List<string> lines, PdfColor? fill, bool centred)
            {
                if (fill.HasValue)
                    Pdf.FillRectangle(page, left, top, width, height, fill.Value);

                double baseline = top + CellPadding + BodySize;
                foreach (string line in lines)
                {
                    double x = centred
                        ? left + (width - SimplePdf.TextWidth(line, BodySize)) / 2
                        : left + CellPadding;
                    Pdf.Text(page, x, baseline, BodySize, Black, line);
                    baseline += CellLeading;
                }

                Pdf.FillRectangle(page, left, top, width, CellBorder, Black);
                Pdf.FillRectangle(page, left, top + height - CellBorder, width, CellBorder, Black);
                Pdf.FillRectangle(page, left, top, CellBorder, height, Black);
                Pdf.FillRectangle(page, left + width - CellBorder, top, CellBorder, height, Black);
            }

            private static List<string>[] Wrapped(IReadOnlyList<string> cells) =>
                cells.Select((cell, column) =>
                    PlanComparisonPdf.Wrap(cell, ColumnWidths[column] - 2 * CellPadding, BodySize)).ToArray();

            private static double RowHeight(int lineCount) => 2 * CellPadding + Math.Max(1, lineCount) * CellLeading + 2;

            private static PdfColor? Fill(SyntheticCtHighlight highlight)
            {
                switch (highlight)
                {
                    case SyntheticCtHighlight.Pass:
                        return PassFill;
                    case SyntheticCtHighlight.Fail:
                        return FailFill;
                    default:
                        return null;
                }
            }
        }
    }
}
