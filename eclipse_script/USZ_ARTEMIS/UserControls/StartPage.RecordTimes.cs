using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using USZ_ARTEMIS.Configuration;
using USZ_ARTEMIS.Core.Timing;
using USZ_ARTEMIS.Tools;
using VMS.TPS.Common.Model.API;
using VMS.TPS.Common.Model.Types;

namespace USZ_ARTEMIS
{
    public partial class StartPage
    {
        private const string RecordTimesTitle = "Record times";

        /// <summary>
        /// Shows the planning and treatment timestamps of every plan in the open course. The planning columns come
        /// from ESAPI. ESAPI 19 has no patient-wide list of treatment records, so treatment start and end, and the
        /// assignment of CBCTs to fractions, come from the ARIA database. Reads only; nothing is saved.
        /// </summary>
        private void BtnRecordTimes_Click(object sender, RoutedEventArgs e)
        {
            Course course = GetSelectedPlan()?.Course ?? context.Course;
            if (context.Patient == null || course == null)
            {
                MessageBox.Show("Open a patient and a course or plan first.", RecordTimesTitle,
                    MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }

            RecordTimesTable table = null;
            string deliveryError = null;
            string readError = null;
            Cursor previousCursor = Mouse.OverrideCursor;
            Mouse.OverrideCursor = Cursors.Wait;
            try
            {
                List<PlanTimes> plans = course.PlanSetups
                    .OrderBy(plan => plan.CreationDateTime ?? DateTime.MaxValue)
                    .ThenBy(plan => plan.Id, StringComparer.OrdinalIgnoreCase)
                    .Select(ReadPlanTimes)
                    .ToList();

                List<CbctImage> cbcts = context.Patient.Studies
                    .SelectMany(study => study.Images3D)
                    .Where(image => image.Modality == SeriesModality.CT && RecordTimes.IsCbct(image.Id, image.ImageType))
                    .Select(image => new CbctImage { Id = image.Id, Created = image.CreationDateTime })
                    .ToList();

                List<DeliveryRecord> deliveries = null;
                try
                {
                    deliveries = AriaTreatmentRecords.Read(AppPaths.AriaDatabaseSettingsPath, context.Patient.Id);
                }
                catch (Exception ex)
                {
                    deliveryError = ex.Message;
                    if (!string.IsNullOrWhiteSpace(AppPaths.ConfigurationLoadError))
                        deliveryError += " " + AppPaths.ConfigurationLoadError;
                }

                table = RecordTimes.Build(plans, deliveries, cbcts);
            }
            catch (Exception ex)
            {
                readError = ex.Message;
            }
            finally
            {
                Mouse.OverrideCursor = previousCursor;
            }

            if (readError != null)
            {
                MessageBox.Show("Could not read the plan times.\n\n" + readError, RecordTimesTitle,
                    MessageBoxButton.OK, MessageBoxImage.Error);
                return;
            }

            ShowRecordTimes(table, course.Id, deliveryError);
        }

        private static PlanTimes ReadPlanTimes(PlanSetup plan)
        {
            StructureSet structureSet = plan.StructureSet;
            var image = structureSet?.Image;
            List<ApprovalHistoryEntry> approvals = (plan.ApprovalHistory ?? Enumerable.Empty<ApprovalHistoryEntry>()).ToList();

            return new PlanTimes
            {
                PlanId = plan.Id,
                PlanUid = plan.UID,
                PlanningImageId = image?.Id,
                PlanningImageCreated = image?.CreationDateTime,
                StructureSetModified = LastModified(structureSet),
                PlanCreated = plan.CreationDateTime,
                PlanningApproved = LatestApproval(approvals, PlanSetupApprovalStatus.PlanningApproved),
                TreatmentApproved = LatestApproval(approvals, PlanSetupApprovalStatus.TreatmentApproved)
            };
        }

        // The structure set and each structure have their own history time; the latest is the last modification.
        private static DateTime? LastModified(StructureSet structureSet)
        {
            if (structureSet == null)
                return null;

            DateTime latest = structureSet.HistoryDateTime;
            foreach (Structure structure in structureSet.Structures)
            {
                if (structure.HistoryDateTime > latest)
                    latest = structure.HistoryDateTime;
            }
            return latest;
        }

        private static DateTime? LatestApproval(IEnumerable<ApprovalHistoryEntry> approvals, PlanSetupApprovalStatus status)
        {
            DateTime? latest = null;
            foreach (ApprovalHistoryEntry entry in approvals)
            {
                if (entry.ApprovalStatus == status && (!latest.HasValue || entry.ApprovalDateTime > latest.Value))
                    latest = entry.ApprovalDateTime;
            }
            return latest;
        }

        private void ShowRecordTimes(RecordTimesTable table, string courseId, string deliveryError)
        {
            var grid = new DataGrid
            {
                AutoGenerateColumns = false,
                IsReadOnly = true,
                CanUserAddRows = false,
                CanUserDeleteRows = false,
                CanUserSortColumns = false,
                SelectionUnit = DataGridSelectionUnit.FullRow,
                HeadersVisibility = DataGridHeadersVisibility.Column,
                GridLinesVisibility = DataGridGridLinesVisibility.Horizontal,
                ItemsSource = table.Rows.Select(row => RecordTimes.Cells(row, table.DeliveriesAvailable)).ToList()
            };
            for (int i = 0; i < RecordTimes.Headers.Count; i++)
            {
                grid.Columns.Add(new DataGridTextColumn
                {
                    Header = RecordTimes.Headers[i],
                    Binding = new Binding("[" + i + "]")
                });
            }

            var layout = new DockPanel { Margin = new Thickness(12) };

            var notes = new StackPanel { Margin = new Thickness(0, 0, 0, 8) };
            notes.Children.Add(new TextBlock
            {
                Text = $"Course {courseId}: one row per delivered fraction, or per plan without recorded treatment.",
                TextWrapping = TextWrapping.Wrap
            });
            if (deliveryError != null)
            {
                notes.Children.Add(new TextBlock
                {
                    Text = "\u26A0 Treatment records are not available, so fraction, CBCT and treatment times show n/a. " +
                           deliveryError,
                    Foreground = Brushes.DarkOrange,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 4, 0, 0)
                });
            }
            else if (table.UnassignedCbcts.Count > 0)
            {
                notes.Children.Add(new TextBlock
                {
                    Text = "\u26A0 CBCTs without a recorded treatment after them (not in the table): " +
                           string.Join("; ", table.UnassignedCbcts.Select(cbct =>
                               cbct.Id + " " + (cbct.Created.HasValue ? RecordTimes.FormatTimestamp(cbct.Created) : "(no time)"))),
                    Foreground = Brushes.DarkOrange,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 4, 0, 0)
                });
            }
            DockPanel.SetDock(notes, Dock.Top);
            layout.Children.Add(notes);

            var buttons = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Margin = new Thickness(0, 8, 0, 0)
            };
            var copy = new Button { Content = "Copy table", MinWidth = 100, Height = 28, Margin = new Thickness(0, 0, 8, 0) };
            var close = new Button { Content = "Close", MinWidth = 80, Height = 28, IsCancel = true };
            buttons.Children.Add(copy);
            buttons.Children.Add(close);
            DockPanel.SetDock(buttons, Dock.Bottom);
            layout.Children.Add(buttons);
            layout.Children.Add(grid);

            var owner = ResolveShownOwnerWindow();
            if (owner != null)
                new WindowInteropHelper(owner).EnsureHandle();

            var window = new Window
            {
                Title = $"{RecordTimesTitle} - {courseId}",
                Owner = owner,
                WindowStartupLocation = owner == null ? WindowStartupLocation.CenterScreen : WindowStartupLocation.CenterOwner,
                ShowInTaskbar = false,
                Width = Math.Min(1400, SystemParameters.WorkArea.Width),
                Height = 500,
                MinWidth = 600,
                MinHeight = 250,
                Content = layout
            };
            copy.Click += (s, args) =>
            {
                try
                {
                    Clipboard.SetText(RecordTimes.ToTabSeparated(table));
                }
                catch (Exception ex)
                {
                    MessageBox.Show("Could not copy the table.\n\n" + ex.Message, RecordTimesTitle,
                        MessageBoxButton.OK, MessageBoxImage.Error);
                }
            };
            close.Click += (s, args) => window.Close();
            window.ShowDialog();
        }
    }
}
