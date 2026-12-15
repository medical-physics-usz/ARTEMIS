using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Interop;
using System.Windows.Media;
using USZ_ARTEMIS.Configuration;
using USZ_ARTEMIS.Core.QA;
using USZ_ARTEMIS.Core.Report;
using USZ_ARTEMIS.QA;
using USZ_ARTEMIS.Tools;
using VMS.TPS.Common.Model.API;
using VMS.TPS.Common.Model.Types;

namespace USZ_ARTEMIS
{
    public partial class StartPage
    {
        private const string QaOkPrefix = "\u2713 ";
        private const string QaWarningPrefix = "\u26A0 ";
        private const string QaErrorPrefix = "\u2717 ";

        private void BtnComparePlans_Click(object sender, RoutedEventArgs e)
        {
            txtOutputQA.Document.Blocks.Clear();
            PlanSetup selectedPlan = GetSelectedPlan();
            if (selectedPlan == null)
            {
                MessageBox.Show("Open a plan to compare.", "Compare plans",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }

            PlanSetup originalPlan = QA.Tools.GetOriginalPlan(selectedPlan) ?? SelectBasePlan(selectedPlan);
            if (originalPlan == null)
                return;

            if (selectedPlan.PrimaryReferencePoint == null || originalPlan.PrimaryReferencePoint == null ||
                selectedPlan.StructureSet == null || originalPlan.StructureSet == null)
            {
                MessageBox.Show(
                    $"Both plans ({selectedPlan.Id} and {originalPlan.Id}) need a primary reference point and a structure set.",
                    "Compare plans", MessageBoxButton.OK, MessageBoxImage.Warning);
                return;
            }

            // List fields in treatment order; pairing keeps the selected plan's order.
            List<Beam> therapyBeamsSelected = selectedPlan.Beams.Where(beam => !beam.IsSetupField)
                .OrderBy(beam => beam.BeamNumber).ToList();
            List<Beam> therapyBeamsOriginal = originalPlan.Beams.Where(beam => !beam.IsSetupField)
                .OrderBy(beam => beam.BeamNumber).ToList();

            PlanComparisonReport report = BuildPlanComparison(
                selectedPlan, originalPlan, therapyBeamsSelected, therapyBeamsOriginal);

            // Accela plans get the report window with its PDF export; Edge and TrueBeam keep the text box.
            if (therapyBeamsSelected.Count > 0 && therapyBeamsSelected.All(IsAccelaBeam))
            {
                FlowDocument note = new FlowDocument { PagePadding = new Thickness(4) };
                AddQaOutputLine(note, report.Heading);
                AddQaOutputLine(note, "The comparison report opened in a separate window. Use Save as PDF there.");
                txtOutputQA.Document = note;
                ShowPlanComparisonReport(report, selectedPlan, originalPlan, therapyBeamsSelected);
                return;
            }

            txtOutputQA.Document = RenderPlanComparison(report);
        }

        private static PlanComparisonReport BuildPlanComparison(PlanSetup selectedPlan, PlanSetup originalPlan,
            IReadOnlyList<Beam> therapyBeamsSelected, IReadOnlyList<Beam> therapyBeamsOriginal)
        {
            var groups = new List<PlanComparisonGroup>();
            groups.AddRange(PlanComparisonReport.PrescriptionChecks(
                selectedPlan.DosePerFraction.ValueAsString.Equals(originalPlan.DosePerFraction.ValueAsString),
                selectedPlan.PrimaryReferencePoint.Id.Equals(originalPlan.PrimaryReferencePoint.Id)));

            groups.AddRange(MlcMetricComparison.Groups(
                therapyBeamsSelected.Select(ReadMlcMetrics).ToList(),
                therapyBeamsOriginal.Select(ReadMlcMetrics).ToList()));

            groups.Add(new PlanComparisonGroup(PlanComparisonReport.TargetVolumesTitle,
                QA.Tools.GetAllTargetVolumeComparisons(selectedPlan, originalPlan)
                    .Select(comparison => PlanComparisonLine.Check(comparison.Text, comparison.Status))));

            groups.Add(PlanComparisonReport.MonitorUnitChange(
                therapyBeamsSelected.Sum(beam => beam.Meterset.Value),
                therapyBeamsOriginal.Sum(beam => beam.Meterset.Value)));

            return new PlanComparisonReport(selectedPlan.Id, originalPlan.Id, groups);
        }

        /// <summary>The QA text box: the heading, then every group followed by a separator.</summary>
        private static FlowDocument RenderPlanComparison(PlanComparisonReport report)
        {
            FlowDocument document = new FlowDocument
            {
                PagePadding = new Thickness(4)
            };
            AddQaOutputLine(document, report.Heading);
            foreach (PlanComparisonGroup group in report.Groups)
            {
                foreach (PlanComparisonLine line in group.Lines)
                {
                    if (line.Status.HasValue)
                        AddQaStatusLine(document, line.Text, line.Status.Value);
                    else
                        AddQaOutputLine(document, line.Text);
                }
                AddQaOutputSeparator(document);
            }

            return document;
        }

        private void ShowPlanComparisonReport(PlanComparisonReport report, PlanSetup selectedPlan,
            PlanSetup originalPlan, IReadOnlyList<Beam> therapyBeamsSelected)
        {
            string patientId = context.Patient?.Id ?? "";
            string courseId = selectedPlan.Course?.Id ?? "?";
            string machines = string.Join(", ", therapyBeamsSelected
                .Select(beam => beam.TreatmentUnit?.Id ?? "no machine")
                .Distinct(StringComparer.OrdinalIgnoreCase));
            string description = $"Patient {patientId}   |   Course {courseId}   |   Plan {selectedPlan.Id}   |   " +
                $"Base plan {originalPlan.Id}   |   Machine {machines}";
            var provenance = new ReportProvenance(
                GetPluginVersion(), DateTime.Now, context.CurrentUser?.Name, context.CurrentUser?.Id);
            string fileName = PlanComparisonView.SafeFileName(
                $"Plan_Comparison_ESAPI_{patientId}_{courseId}_{selectedPlan.Id}_vs_{originalPlan.Id}.pdf");

            var owner = ResolveShownOwnerWindow();
            if (owner != null)
                new WindowInteropHelper(owner).EnsureHandle();

            var window = new Window
            {
                Title = $"{PlanComparisonText.Title} - {PlanComparisonText.Subtitle} - {courseId} / {selectedPlan.Id} vs {originalPlan.Id}",
                Owner = owner,
                WindowStartupLocation = owner == null ? WindowStartupLocation.CenterScreen : WindowStartupLocation.CenterOwner,
                ShowInTaskbar = false,
                // Fit the full report width, but never wider than the screen.
                SizeToContent = SizeToContent.Width,
                MaxWidth = SystemParameters.WorkArea.Width,
                Height = 760,
                MinWidth = 600,
                MinHeight = 400,
                Content = new PlanComparisonView(report, description, provenance, patientId, fileName)
            };
            window.ShowDialog();
        }

        private static string GetPluginVersion()
        {
            Assembly assembly = typeof(StartPage).Assembly;
            AssemblyInformationalVersionAttribute informational =
                assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>();
            return informational?.InformationalVersion ?? assembly.GetName().Version.ToString();
        }

        private static bool IsAccelaBeam(Beam beam)
        {
            return DoseCheckLauncher.IsAccelaMachine(beam.TreatmentUnit?.Id);
        }

        private static BeamMlcMetrics ReadMlcMetrics(Beam beam)
        {
            // Like USZ_MLC_Calculator, weight the plan values only by a meterset given in MU.
            MetersetValue meterset = beam.Meterset;
            double monitorUnits = meterset.Unit == DosimeterUnit.MU ? meterset.Value : double.NaN;
            if (!IsAccelaBeam(beam))
                return BeamMlcMetrics.ForMmo(beam.Id, monitorUnits, MetricsCalc.GetMeanMlcOpening(beam));

            List<ControlPoint> controlPoints = beam.ControlPoints.ToList();
            List<float[,]> leafPositions = controlPoints.Select(controlPoint => controlPoint.LeafPositions).ToList();
            // Accela reports both MLC layers in LeafPositions; score the intersected aperture.
            SmallApertureScoreResult sas10 =
                SmallApertureScore.Calculate(leafPositions, StackedMlcGeometry.Accela);
            MlcComplexityResult complexity = MlcComplexity.CalculateField(
                leafPositions,
                controlPoints.Select(controlPoint => controlPoint.MetersetWeight).ToList(),
                StackedMlcGeometry.Accela);
            return BeamMlcMetrics.ForAccela(beam.Id, monitorUnits, sas10, complexity);
        }

        private PlanSetup SelectBasePlan(PlanSetup selectedPlan)
        {
            Course course = selectedPlan.Course;
            var candidates = course.PlanSetups
                .Where(plan => !string.Equals(plan.Id, selectedPlan.Id, StringComparison.Ordinal))
                .OrderBy(plan => plan.Id, StringComparer.OrdinalIgnoreCase)
                .ToList();

            if (candidates.Count == 0)
            {
                MessageBox.Show($"Course {course.Id} has no other plans to compare with {selectedPlan.Id}.",
                    "Select base plan", MessageBoxButton.OK, MessageBoxImage.Information);
                return null;
            }

            var owner = ResolveShownOwnerWindow();
            if (owner != null)
                new WindowInteropHelper(owner).EnsureHandle();

            var dialog = new Window
            {
                Title = "Select base plan",
                Owner = owner,
                WindowStartupLocation = owner == null ? WindowStartupLocation.CenterScreen : WindowStartupLocation.CenterOwner,
                ShowInTaskbar = false,
                Width = 420,
                Height = 340,
                MinWidth = 340,
                MinHeight = 260
            };
            var prompt = new TextBlock
            {
                Text = $"No original plan was found automatically for {selectedPlan.Id}. " +
                       $"Select a base plan from course {course.Id}.",
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 8)
            };
            var plans = new ListBox { ItemsSource = candidates, DisplayMemberPath = nameof(PlanSetup.Id) };
            var compare = new Button { Content = "Compare", MinWidth = 80, IsDefault = true, IsEnabled = false };
            plans.SelectionChanged += (sender, args) => compare.IsEnabled = plans.SelectedItem != null;
            compare.Click += (sender, args) => dialog.DialogResult = true;

            var buttons = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Margin = new Thickness(0, 8, 0, 0)
            };
            buttons.Children.Add(compare);
            buttons.Children.Add(new Button
            {
                Content = "Cancel", MinWidth = 80, IsCancel = true, Margin = new Thickness(8, 0, 0, 0)
            });

            var content = new DockPanel { Margin = new Thickness(12) };
            DockPanel.SetDock(prompt, Dock.Top);
            DockPanel.SetDock(buttons, Dock.Bottom);
            content.Children.Add(prompt);
            content.Children.Add(buttons);
            content.Children.Add(plans);
            dialog.Content = content;

            return dialog.ShowDialog() == true ? (PlanSetup)plans.SelectedItem : null;
        }

        private static void AddQaStatusLine(FlowDocument document, string text, QaStatus status)
        {
            switch (status)
            {
                case QaStatus.Acceptable:
                    AddQaOutputLine(document, QaOkPrefix + text, Brushes.Green);
                    break;
                case QaStatus.Warning:
                    AddQaOutputLine(document, QaWarningPrefix + text, Brushes.DarkOrange);
                    break;
                case QaStatus.Error:
                    AddQaOutputLine(document, QaErrorPrefix + text, Brushes.Red);
                    break;
                default:
                    throw new ArgumentOutOfRangeException(nameof(status), status, null);
            }
        }

        private static void AddQaOutputLine(FlowDocument document, string text, Brush foreground = null)
        {
            Run run = new Run(text);
            if (foreground != null)
            {
                run.Foreground = foreground;
            }

            document.Blocks.Add(new Paragraph(run)
            {
                Margin = new Thickness(0)
            });
        }

        private static void AddQaOutputSeparator(FlowDocument document)
        {
            AddQaOutputLine(document, "________________");
            document.Blocks.Add(new Paragraph
            {
                Margin = new Thickness(0),
                FontSize = 6
            });
        }

        private void CbMachine_SelectionChanged(object sender, SelectionChangedEventArgs e)
        {
            UpdateQaActions();
        }

        private void UpdateQaActions()
        {
            // SelectionChanged can fire before the QA buttons are created by XAML.
            if (btnDoseCheckWaterQa == null)
                return;

            string machineId = GetSelectedMachineId();
            bool isAccela = DoseCheckLauncher.IsAccelaMachine(machineId);
            bool isSciMoCaMachine = string.Equals(machineId, "Edge2018", StringComparison.OrdinalIgnoreCase)
                || string.Equals(machineId, "TrueBeam3232", StringComparison.OrdinalIgnoreCase);

            btnSendSciMoCa.Visibility = isSciMoCaMachine ? Visibility.Visible : Visibility.Collapsed;
            btnSendDoseCheck.Visibility = isAccela ? Visibility.Visible : Visibility.Collapsed;
            btnDoseCheckWaterQa.IsEnabled = isAccela;
            btnEclipseWaterQa.IsEnabled = !isAccela;
        }

        private void BtnEclipseWaterQa_Click(object sender, RoutedEventArgs e)
        {
            if (TryGetQaPlan(out _))
                PerformEclipseWaterQa();
        }

        private void PerformEclipseWaterQa()
        {
            Course qaCourse = Tools.Actions.CreateQaCourse(context, GetSelectedCourse());
            qaCourse.CopyPlanSetup(GetSelectedPlan());
            StructureSet qaStructureSetWater = Tools.Actions.CreateQaStructureSet(context, GetSelectedPlan(), "QW");
            PlanSetup qaPlanWater = Tools.Actions.CreateQaPlan(context, GetSelectedCourse(), GetSelectedPlan(), "QW");

            Tools.Actions.OverrideBody(
                context,
                GetSelectedCourse(),
                GetSelectedPlan(),
                "QW",
                qaStructureSetWater.Structures.FirstOrDefault(s => s.DicomType == "EXTERNAL"));

            Tools.Actions.RecalculatePlan(context, GetSelectedPlan(), qaPlanWater);
            Tools.Actions.RenameCopyPlan(context, GetSelectedPlan(), GetSelectedCourse());
            SyntheticCT.CreatePDF(context, GetSelectedPlan(), qaPlanWater);
        }

        private void BtnSendSciMoCa_Click(object sender, RoutedEventArgs e)
        {
            if (!TryGetQaPlan(out PlanSetup plan))
                return;

            try
            {
                if (!plan.IsDoseValid || string.IsNullOrWhiteSpace(plan.Dose?.UID))
                    throw new InvalidOperationException("Calculate the dose of the open plan before sending it.");

                Scimoca.SendToScimoca(context.Patient.Id, plan.Id, plan.UID, plan.Dose.UID, Environment.UserName);
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, "Send to SciMoCa", MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }

        private async void BtnSendDoseCheck_Click(object sender, RoutedEventArgs e)
        {
            if (TryGetQaPlan(out PlanSetup plan, requireAccela: true))
                await RunDoseCheckAsync(plan, waterPsqa: false);
        }

        private async void BtnDoseCheckWaterQa_Click(object sender, RoutedEventArgs e)
        {
            if (TryGetQaPlan(out PlanSetup plan, requireAccela: true))
                await RunDoseCheckAsync(plan, waterPsqa: true);
        }

        private bool TryGetQaPlan(out PlanSetup plan, bool requireAccela = false)
        {
            plan = GetSelectedPlan();
            try
            {
                if (plan == null || context.Patient == null)
                    throw new InvalidOperationException("Open the treatment plan in Eclipse before running QA.");

                DoseCheckLauncher.ValidateQaMachine(GetSelectedMachineId(), plan.Beams
                    .Where(beam => !beam.IsSetupField)
                    .Select(beam => beam.TreatmentUnit?.Id), requireAccela);
                return true;
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, "Treatment Machine", MessageBoxButton.OK, MessageBoxImage.Warning);
                return false;
            }
        }

        private async Task RunDoseCheckAsync(PlanSetup plan, bool waterPsqa)
        {
            string title = waterPsqa ? "DoseCHECK water PSQA" : "Send to DoseCHECK";
            string executable = waterPsqa ? AppPaths.DoseCheckPsqaExecutablePath : AppPaths.DoseCheckExecutablePath;
            string workingDirectory = waterPsqa ? AppPaths.DoseCheckPsqaWorkingDirectory : AppPaths.DoseCheckWorkingDirectory;
            try
            {
                if (!string.IsNullOrWhiteSpace(AppPaths.ConfigurationLoadError))
                    throw new InvalidOperationException(AppPaths.ConfigurationLoadError);
                if (!plan.IsDoseValid)
                    throw new InvalidOperationException("Calculate and save the dose of the open plan before exporting it.");

                var startInfo = DoseCheckLauncher.CreateStartInfo(executable, workingDirectory,
                    context.Patient.Id, plan.Id, plan.UID, plan.Dose?.UID, Environment.UserName, waterPsqa);
                int exitCode = await ExternalProcessLauncher.RunAsync(startInfo);
                if (exitCode != 0)
                    throw new InvalidOperationException(
                        $"The exporter exited with code {exitCode}. Verify that the plan and dose were saved in Eclipse.\n" +
                        $"Review the exporter log in {Path.Combine(Path.GetDirectoryName(executable), "logs")} " +
                        "and check DoseCHECK for partial delivery before retrying.");

                MessageBox.Show(
                    "The DoseCHECK DICOM listener accepted the export. Check DoseCHECK for the result.",
                    title, MessageBoxButton.OK, MessageBoxImage.Information);
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, title, MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }

        private void BtnPerformRegCheck_Click(object sender, RoutedEventArgs e)
        {
            string exePath = AppPaths.RegistrationCheckExecutablePath;

            if (!File.Exists(exePath))
            {
                MessageBox.Show($"Executable not found:\n{exePath}", "Error", MessageBoxButton.OK, MessageBoxImage.Error);
                return;
            }

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = exePath,
                    UseShellExecute = true,
                    WorkingDirectory = Path.GetDirectoryName(exePath)
                };

                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show($"Failed to start:\n{exePath}\n\n{ex.Message}", "Error", MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }
    }
}
