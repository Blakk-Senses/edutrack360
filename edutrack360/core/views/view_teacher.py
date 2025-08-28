# --- Standard Library ---
import os
import io
import json
import logging
import datetime
from decimal import Decimal
from dateutil import parser
from datetime import time, timedelta

# --- Django Core ---
from django.utils.timezone import now, localdate, localtime
from django.utils.text import slugify
from django.core.files.storage import default_storage
from django.core.paginator import Paginator
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Max, Value, Sum, F, FloatField
from django.db.models.functions import Coalesce
from django.http import (
    HttpResponse, JsonResponse, HttpResponseForbidden
)
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import (
    require_http_methods, require_POST, require_GET
)

# --- Third-party Libraries ---
import pandas as pd
from openpyxl import Workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer
)
from reportlab.graphics.shapes import Drawing
from reportlab.graphics.charts.barcharts import VerticalBarChart

# --- Internal Imports ---
from core.forms import ResultUploadForm
from core.models import (
    Department, Subject, Result, ClassTeacher, SubjectTeacher,
    ClassGroup, StudentMark, StudentAttendance,
    Student, StudentClassHistory, TermConfig
)

# --- Logging ---
logger = logging.getLogger(__name__)

# --- User Model ---
User = get_user_model()



def settings(request):
    return render(request, 'teacher/settings.html')

# Helper function for error handling
def error_response(message, status=400):
    return JsonResponse({"error": message}, status=status)

#---------------- API ENDPOINTS ----------------------
@login_required
def get_departments(request):
    """Fetch all departments belonging to the logged-in user's school."""
    if not hasattr(request.user, "school") or request.user.school is None:
        return JsonResponse({"departments": []})  # Return empty list instead of error

    departments = Department.objects.filter(schools=request.user.school).values("id", "name")
    return JsonResponse({"departments": list(departments)})

@login_required
def get_class_department(request, class_group_id):
    try:
        class_group = ClassGroup.objects.get(id=class_group_id)
        return JsonResponse({"department_id": class_group.department.id})
    except ClassGroup.DoesNotExist:
        return JsonResponse({"error": "Class group not found"}, status=404)
    

@login_required
def get_classes(request):
    """Fetch all class groups for the logged-in user's school."""
    try:
        classes = ClassGroup.objects.filter(school=request.user.school).values("id", "name")
        return JsonResponse({"classes": list(classes)})
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@login_required
def get_classes_by_department(request, department_id):
    """Fetch classes based on the selected department."""
    try:
        department = Department.objects.get(id=department_id, schools=request.user.school)
        classes = ClassGroup.objects.filter(department=department).values("id", "name")
        return JsonResponse({"classes": list(classes)})
    except Department.DoesNotExist:
        return JsonResponse({"error": "Invalid department selection"}, status=400)

@login_required
def get_subjects_by_department(request, department_id):
    """Fetch subjects based on the selected department."""
    try:
        department = Department.objects.get(id=department_id)
        subjects = department.subjects.values("id", "name")  # Use related_name from ManyToManyField
        return JsonResponse({"subjects": list(subjects)})
    except Department.DoesNotExist:
        return JsonResponse({"error": "Invalid department selection"}, status=400)



@login_required
def get_available_terms(request):
    """Returns available academic terms and years with smart default for current date."""

    today = localdate()
    
    # Generate academic years
    academic_years = [{"id": year, "name": f"{year}/{year+1}"} for year in range(2020, 2050)]

    # Terms list
    terms = [{"id": i+1, "name": term} for i, term in enumerate(["Term 1", "Term 2", "Term 3"])]

    # Get query param if provided
    academic_year_str = request.GET.get("academic_year", "")
    
    # Default academic year
    if "/" in academic_year_str:
        try:
            base_year = int(academic_year_str.split("/")[0])
        except ValueError:
            base_year = today.year
        academic_year_str = academic_year_str
    else:
        try:
            base_year = int(academic_year_str) if academic_year_str else today.year
        except ValueError:
            base_year = today.year
        academic_year_str = f"{base_year}/{base_year + 1}"

    # Determine current term based on today's date
    current_term_config = TermConfig.objects.filter(
        start_date__lte=today,
        end_date__gte=today
    ).order_by('start_date').first()

    if current_term_config:
        selected_term_name = current_term_config.term
        selected_academic_year = current_term_config.academic_year
    else:
        # Fallback to last past term
        last_term = TermConfig.objects.filter(end_date__lt=today).order_by('-end_date').first()
        if last_term:
            selected_term_name = last_term.term
            selected_academic_year = last_term.academic_year
        else:
            # If no terms exist, fallback to first term of the requested/default academic year
            selected_term_name = "Term 1"
            selected_academic_year = academic_year_str

    # Convert academic_years and terms to simple lists for frontend
    academic_year_names = [ay["name"] for ay in academic_years]
    term_names = [t["name"] for t in terms]

    return JsonResponse({
        "academic_years": academic_year_names,
        "terms": term_names,
        "selected_academic_year": selected_academic_year,
        "selected_term": selected_term_name
    })

def get_smart_term(default_year=None):
    """
    Returns the term and academic year based on today.
    - If today falls within a term → return that term
    - Else → return the last past term
    - If no past term exists → return Term 1 of default/current year
    """
    today = localdate()

    # Determine base academic year
    base_year = default_year or today.year
    academic_year_str = f"{base_year}/{base_year + 1}"

    # Check if today falls within a term
    current_term = TermConfig.objects.filter(
        start_date__lte=today, end_date__gte=today
    ).order_by("start_date").first()

    if current_term:
        return current_term.term, current_term.academic_year

    # Fallback to last past term
    last_term = TermConfig.objects.filter(end_date__lt=today).order_by("-end_date").first()
    if last_term:
        return last_term.term, last_term.academic_year

    # No past term exists, fallback to first term of default/current year
    return "Term 1", academic_year_str



@login_required
def get_students_by_class(request, class_id):
    teacher = request.user.teacher_profile

    # Check teacher assignment
    if not ClassTeacher.objects.filter(teacher=teacher, assigned_class_id=class_id).exists():
        return JsonResponse({"error": "You are not assigned to this class."}, status=403)

    # Validate academic year
    academic_year = request.GET.get("academic_year")
    if not academic_year:
        return JsonResponse({"error": "Academic year is required."}, status=400)

    # Get students in class and year
    student_ids = StudentClassHistory.objects.filter(
        class_group_id=class_id,
        academic_year=academic_year
    ).values_list("student_id", flat=True)

    students = Student.objects.filter(id__in=student_ids).order_by("last_name", "first_name").values(
        "id", "first_name", "middle_name", "last_name"
    )

    # Build names as Last + First + Middle
    student_list = [
        {
            "id": s["id"],
            "name": f"{s['last_name']} {s['first_name']} {s['middle_name'] if s['middle_name'] else ''}".strip()
        }
        for s in students
    ]

    return JsonResponse({"students": student_list})



@require_http_methods(["GET"])
def get_class_students(request, class_id):
    """API endpoint to get students in a class, sorted by last name, first name, middle name"""
    try:
        academic_year = request.GET.get('academic_year')
        if not academic_year:
            return JsonResponse({'error': 'Academic year parameter is required'}, status=400)

        # Verify class exists
        try:
            class_group = ClassGroup.objects.get(id=class_id)
        except ClassGroup.DoesNotExist:
            return JsonResponse({'error': 'Class not found'}, status=404)

        # Get all student IDs for this class/year
        student_ids = StudentClassHistory.objects.filter(
            class_group_id=class_id,
            academic_year=academic_year,
        ).values_list("student_id", flat=True)

        # Fetch and sort students
        students = (
            Student.objects.filter(id__in=student_ids)
            .order_by(
                Coalesce(F("last_name"), Value("")),
                Coalesce(F("first_name"), Value("")),
                Coalesce(F("middle_name"), Value(""))
            )
        )

        # Prepare JSON response
        student_data = [
            {
                'id': s.id,
                'admission_number': s.admission_number or '',
                'name': f"{s.last_name} {s.first_name} {s.middle_name or ''}".strip()
            }
            for s in students
        ]

        return JsonResponse({
            'students': student_data,
            'class_name': class_group.name,
            'academic_year': academic_year
        })

    except Exception as e:
        logger.error(f"Unexpected error in get_class_students: {str(e)}", exc_info=True)
        return JsonResponse({'error': 'An unexpected error occurred'}, status=500)


#-------------------- SUBJECT TEACHER -------------------

def get_subject_performance_context(request):
    """Generates subject performance analysis for a subject teacher with smart term fallback."""

    # 🔥 Smart Term System (fallbacks to today)
    smart_term, smart_year = get_smart_term()

    academic_year = request.GET.get("academic_year", "").strip() or smart_year
    selected_term = request.GET.get("term", "").strip() or smart_term
    selected_subject = request.GET.get("subject", "all")
    selected_class = request.GET.get("class_group", "all")

    # Build valid year range (current + 2 previous years)
    base_year = int(academic_year.split("/")[0])
    prev_1 = f"{base_year - 1}/{base_year}"
    prev_2 = f"{base_year - 2}/{base_year - 1}"
    academic_years = [prev_2, prev_1, academic_year]

    valid_years = academic_years
    academic_year = academic_year if academic_year in valid_years else smart_year

    # Standard 3 terms
    all_terms = ["Term 1", "Term 2", "Term 3"]
    selected_term = selected_term if selected_term in all_terms else smart_term

    # Term sequence for trend analysis
    if selected_term == "Term 1":
        term_sequence = [("Term 2", prev_1), ("Term 3", prev_1), ("Term 1", academic_year)]
    elif selected_term == "Term 2":
        term_sequence = [("Term 3", prev_1), ("Term 1", academic_year), ("Term 2", academic_year)]
    else:  # Term 3
        term_sequence = [("Term 1", academic_year), ("Term 2", academic_year), ("Term 3", academic_year)]

    terms_to_fetch = [t[0] for t in term_sequence]
    term_keys = [f"{t} ({y})" for t, y in term_sequence]

    teacher = request.user.teacher_profile

    subject_teachings = SubjectTeacher.objects.filter(
        teacher=teacher
    ).select_related("subject").prefetch_related("assigned_classes__department", "subject__department")

    assigned_classes = set()
    assigned_subject_ids = set()
    assigned_subjects = set()

    for st in subject_teachings:
        subject_departments = set(st.subject.department.all())
        for class_group in st.assigned_classes.all():
            if class_group.department in subject_departments:
                assigned_classes.add(class_group.id)
                assigned_subject_ids.add(st.subject.id)
                assigned_subjects.add(st.subject.name)

    # Handle subject selection
    if selected_subject != "all":
        matched_subject_id = None
        for st in subject_teachings:
            if st.subject.name == selected_subject:
                matched_subject_id = st.subject.id
                break

        if matched_subject_id:
            assigned_subject_ids = {matched_subject_id}
            assigned_subjects = {selected_subject}
        else:
            assigned_subject_ids = set()
            assigned_subjects = set()

    # Handle class selection
    if selected_class != "all":
        try:
            selected_class_id = int(selected_class)
            if selected_class_id in assigned_classes:
                assigned_classes = {selected_class_id}
        except ValueError:
            pass

    if not assigned_subjects or not assigned_classes:
        return render(request, "teacher/subject_performance_analysis.html", {
            "student_rows": [], "class_average_row": {},
            "term_trend": {}, "academic_trend": {},
            "terms": all_terms, "academic_years": valid_years,
            "selected_year": academic_year, "selected_term": selected_term,
            "selected_subject": selected_subject, "selected_class": selected_class,
            "subjects": list(assigned_subjects), "assigned_classes": [],
            "score_buckets": {}, "heatmap_data": [],
            "term_chart": {}, "year_chart": {},
        })

    # 🧍 Student Performance
    selected_marks = StudentMark.objects.filter(
        class_group_id__in=assigned_classes,
        academic_year=academic_year,
        term=selected_term,
        subject_id__in=assigned_subject_ids,
        student__school_id=teacher.school.id
    ).select_related("student", "subject").order_by("student__last_name")

    student_rows, class_scores = [], []
    for mark in selected_marks:
        if mark.subject.name != selected_subject:
            continue
        student_name = f"{mark.student.last_name} {mark.student.first_name}"
        score = float(mark.mark) if isinstance(mark.mark, Decimal) else mark.mark
        student_rows.append({"name": student_name, "mark": round(score, 2)})
        class_scores.append(score)

    class_average_row = {
        "name": "Class Average",
        "mark": round(sum(class_scores) / len(class_scores), 2) if class_scores else "-"
    }

    # 📊 Term and Year Trends
    q_terms = Q()
    for term, year in term_sequence:
        q_terms |= Q(term=term, academic_year=year)

    trend_marks = StudentMark.objects.filter(
        class_group_id__in=assigned_classes,
        subject_id__in=assigned_subject_ids,
        student__school_id=teacher.school.id
    ).filter(q_terms).select_related("student", "subject")

    term_aggregates = {key: [] for key in term_keys}
    year_aggregates = {year: [] for year in academic_years}

    for mark in trend_marks:
        if mark.subject.name != selected_subject:
            continue
        score = float(mark.mark) if isinstance(mark.mark, Decimal) else mark.mark
        key = f"{mark.term} ({mark.academic_year})"
        if key in term_aggregates:
            term_aggregates[key].append(score)
        year_aggregates[mark.academic_year].append(score)

    term_trend = {
        "Subject": selected_subject,
        **{key: round(sum(v) / len(v), 2) if v else "-" for key, v in term_aggregates.items()}
    }
    academic_trend = {
        "Subject": selected_subject,
        **{year: round(sum(v) / len(v), 2) if v else "-" for year, v in year_aggregates.items()}
    }

    # 🎯 Score Buckets
    score_buckets = {
        "90-100": 0, "80-89": 0, "70-79": 0, "60-69": 0,
        "55-59": 0, "50-54": 0, "45-49": 0, "40-44": 0, "0-39": 0
    }
    for mark in class_scores:
        if mark >= 90: score_buckets["90-100"] += 1
        elif mark >= 80: score_buckets["80-89"] += 1
        elif mark >= 70: score_buckets["70-79"] += 1
        elif mark >= 60: score_buckets["60-69"] += 1
        elif mark >= 55: score_buckets["55-59"] += 1
        elif mark >= 50: score_buckets["50-54"] += 1
        elif mark >= 45: score_buckets["45-49"] += 1
        elif mark >= 40: score_buckets["40-44"] += 1
        else: score_buckets["0-39"] += 1

    heatmap_data = [{"name": row["name"], "mark": float(row["mark"])} for row in student_rows]

    # 📈 Line Chart Labels & Data
    term_labels = [" ".join(label.split(" ")[:2]) for label in list(term_trend.keys())[1:]]
    term_values = [float(val) if isinstance(val, (int, float, Decimal)) else None for val in list(term_trend.values())[1:]]
    year_labels = list(academic_trend.keys())[1:]
    year_values = [float(val) if isinstance(val, (int, float, Decimal)) else None for val in list(academic_trend.values())[1:]]

    class_groups = {cg.id: cg.name for cg in ClassGroup.objects.filter(id__in=assigned_classes)}

    return {
        "student_rows": student_rows,
        "class_average_row": class_average_row,
        "term_trend": term_trend,
        "academic_trend": academic_trend,
        "terms": all_terms,
        "academic_years": valid_years,
        "selected_year": academic_year,
        "selected_term": selected_term,
        "selected_subject": selected_subject,
        "selected_class": selected_class,
        "subjects": list(assigned_subjects),
        "assigned_classes": [{"id": cid, "name": class_groups[cid]} for cid in assigned_classes],
        **{f"bucket_{k.replace('-', '_')}": v for k, v in score_buckets.items()},
        "score_buckets": score_buckets,
        "heatmap_data": heatmap_data,
        "term_chart": {"labels": term_labels, "data": term_values},
        "year_chart": {"labels": year_labels, "data": year_values},
    }




@login_required
def subject_performance_analysis(request):
    context = get_subject_performance_context(request)
    return render(request, "teacher/subject_performance_analysis.html", context)


@login_required
def download_subject_analysis_pdf(request):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=120)
    elements = []
    styles = getSampleStyleSheet()
    subtitle_style = styles['Heading4']

    # ✅ Get context
    context = get_subject_performance_context(request)

    subject = context['selected_subject']
    term = context['selected_term']
    year = context['selected_year']
    class_id = context['selected_class']
    class_group = ClassGroup.objects.get(id=class_id).name
    school_name = f"School: {request.user.school.name}"  # ✅ Prefixed text

    # --- Student Performance Table
    elements.append(Paragraph("Student Performance", subtitle_style))
    student_data = [["Student Name", subject]]
    for row in context["student_rows"]:
        student_data.append([row["name"], row["mark"]])
    student_data.append([context["class_average_row"]["name"], context["class_average_row"]["mark"]])

    student_table = Table(student_data, colWidths=[250, 100])
    student_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor("#eeeeee")),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
    ]))
    elements.extend([student_table, Spacer(1, 20)])

    # --- Term Trend Table
    elements.append(Paragraph("Termly Performance Trend", subtitle_style))
    term_data = [list(context["term_trend"].keys()), list(context["term_trend"].values())]
    term_table = Table(term_data, colWidths=[100] * len(term_data[0]))
    term_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([term_table, Spacer(1, 20)])


    # --- Yearly Trend Table
    elements.append(Paragraph("Yearly Performance Trend", subtitle_style))
    year_data = [list(context["academic_trend"].keys()), list(context["academic_trend"].values())]
    year_table = Table(year_data, colWidths=[100] * len(year_data[0]))
    year_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([year_table, Spacer(1, 20)])

    # --- Score Buckets Table
    elements.append(Paragraph("Score Distribution (Buckets)", subtitle_style))
    bucket_data = [["Score Range", "Number of Students"]]
    for bucket, count in context["score_buckets"].items():
        bucket_data.append([bucket, count])

    bucket_table = Table(bucket_data, colWidths=[150, 150])
    bucket_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([bucket_table, Spacer(1, 20)])

    # --- Build with header
    def draw_custom_header(c, subject, school_name, class_group, academic_year, term):
        page_width, page_height = A4
        teal = colors.HexColor("#f2f2f2")
        white = colors.black

        # Top Teal Banner
        c.setFillColor(teal)
        c.rect(0, page_height - 60, page_width, 60, fill=1, stroke=0)

        # Title - Centered
        c.setFillColor(white)
        c.setFont("Helvetica-Bold", 18)
        title_text = "Subject Performance Report"
        title_width = c.stringWidth(title_text, "Helvetica-Bold", 18)
        c.drawString((page_width - title_width) / 2, page_height - 35, title_text)

        # School Name - Centered
        c.setFont("Helvetica", 12)
        school_width = c.stringWidth(school_name, "Helvetica", 12)
        c.drawString((page_width - school_width) / 2, page_height - 52, school_name)

        # Lower Info Bar - Centered Items
        c.setFillColor(teal)
        c.rect(0, page_height - 85, page_width, 25, fill=1, stroke=0)
        c.setFillColor(white)
        c.setFont("Helvetica-Bold", 10)

        info_text = f"Class: {class_group}    |    Academic Year: {academic_year}    |    Term: {term}"
        info_width = c.stringWidth(info_text, "Helvetica-Bold", 10)
        c.drawString((page_width - info_width) / 2, page_height - 70, info_text)

    doc.build(elements, onFirstPage=lambda c, d: draw_custom_header(c, subject, school_name, class_group, year, term))
    buffer.seek(0)

    # ✅ Build clean filename: "Basic5_Math_Performance_Analysis_2024_2025_Term1.pdf"
    safe_subject = subject.replace(" ", "")
    safe_class = class_group.replace(" ", "")
    safe_year = str(year).replace("/", "_")
    filename = f"{safe_class}_{safe_subject}_Performance_Analysis_{safe_year}_{term}.pdf"

    response = HttpResponse(buffer, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


#------------------ CLASS TEACHER -----------------------

import statistics

def get_class_performance_context(request):
    # Use smart term instead of available terms
    selected_term, academic_year = get_smart_term()

    # Allow override from GET params
    academic_year = request.GET.get("academic_year", academic_year).strip()
    selected_term = request.GET.get("term", selected_term).strip()
    selected_class_id = request.GET.get("class_id", "all")

    teacher = request.user.teacher_profile
    assigned_class_teachers = ClassTeacher.objects.filter(teacher=teacher).select_related("assigned_class")
    assigned_classes = [ct.assigned_class for ct in assigned_class_teachers]

    if not assigned_classes:
        return {
            "student_rows": [],
            "class_average_row": {},
            "terms": [selected_term],
            "academic_years": [academic_year],
            "selected_year": academic_year,
            "selected_term": selected_term,
            "subjects": [],
            "assigned_classes": [],
            "selected_class_id": selected_class_id,
            "selected_class_name": None,
            "score_buckets": {"male": {}, "female": {}},
            "box_chart_data": {},
            "attendance_by_week": [],
            "pass_rate": 0,
            "top_performers": [],
            "needing_attention": []
        }

    # Determine target classes
    if selected_class_id != "all":
        try:
            selected_class = next(cls for cls in assigned_classes if str(cls.id) == selected_class_id)
            target_classes = [selected_class]
        except StopIteration:
            selected_class_id = "all"
            target_classes = assigned_classes
    else:
        target_classes = assigned_classes

    # Fetch marks
    selected_marks = StudentMark.objects.filter(
        class_group__in=target_classes,
        academic_year=academic_year,
        term=selected_term,
        student__school=teacher.school
    ).select_related("student", "subject").order_by("student__last_name", "student__first_name")

    students_map = {}
    subjects = set()
    for mark in selected_marks:
        student_id = mark.student.id
        if student_id not in students_map:
            students_map[student_id] = {
                "name": f"{mark.student.last_name} {mark.student.first_name}",
                "marks": {},
                "avg": "-",
                "attendance_avg": 0,
                "student_obj": mark.student
            }
        try:
            value = float(mark.mark)
        except Exception:
            value = "-"
        students_map[student_id]["marks"][mark.subject.name] = value
        subjects.add(mark.subject.name)

    subjects = sorted(subjects)
    subject_totals = {subject: [] for subject in subjects}
    student_rows = []
    student_averages = []

    for student_data in students_map.values():
        marks = []
        for subject in subjects:
            mark = student_data["marks"].get(subject, "-")
            if isinstance(mark, (int, float)):
                mark_rounded = round(mark, 1)
                marks.append(mark_rounded)
                subject_totals[subject].append(mark_rounded)
                student_data["marks"][subject] = mark_rounded
            else:
                student_data["marks"][subject] = "-"
        avg = round(sum(marks) / len(marks), 1) if marks else "-"
        student_data["avg"] = avg
        if isinstance(avg, (int, float)):
            student_averages.append(avg)
        student_rows.append(student_data)

    class_average_row = {"name": "Subject Average", "marks": {}}
    for subject in subjects:
        scores = subject_totals.get(subject, [])
        avg = round(sum(scores) / len(scores), 1) if scores else "-"
        class_average_row["marks"][subject] = avg
    class_average_row["avg"] = round(sum(student_averages) / len(student_averages), 2) if student_averages else "-"

    # Pass rate
    total_students = len(student_averages)
    pass_count = sum(1 for avg in student_averages if avg >= 50)
    pass_rate = round((pass_count / total_students) * 100, 2) if total_students else 0

    # Score buckets
    bucket_keys = ["90-100", "80-89", "70-79", "60-69", "55-59", "50-54", "45-49", "40-44", "0-39"]
    score_buckets = { "male": {k: 0 for k in bucket_keys}, "female": {k: 0 for k in bucket_keys} }

    for s in student_rows:
        avg = s["avg"]
        if not isinstance(avg, (int, float)):
            continue
        sex = (getattr(s["student_obj"], "sex", "") or "").lower()
        if avg >= 90: bucket = "90-100"
        elif avg >= 80: bucket = "80-89"
        elif avg >= 70: bucket = "70-79"
        elif avg >= 60: bucket = "60-69"
        elif avg >= 55: bucket = "55-59"
        elif avg >= 50: bucket = "50-54"
        elif avg >= 45: bucket = "45-49"
        elif avg >= 40: bucket = "40-44"
        else: bucket = "0-39"
        if sex in score_buckets:
            score_buckets[sex][bucket] += 1

    # Box chart data
    box_chart_data = {}
    if student_averages:
        sorted_scores = sorted(student_averages)
        q1, q3 = statistics.quantiles(sorted_scores, n=4)[0], statistics.quantiles(sorted_scores, n=4)[2]
        box_chart_data = {
            "min": min(sorted_scores),
            "q1": round(q1, 1),
            "median": round(statistics.median(sorted_scores), 1),
            "q3": round(q3, 1),
            "max": max(sorted_scores)
        }

    # Attendance
    attendance_records = StudentAttendance.objects.filter(
        class_id__in=target_classes,
        academic_year=academic_year,
        term=selected_term,
        student__school=teacher.school
    ).select_related('student')

    term_config = TermConfig.objects.filter(
        school=teacher.school,
        academic_year=academic_year,
        term=selected_term
    ).first()

    attendance_by_week = []
    if term_config:
        current = term_config.start_date

        # Align first week to Monday
        if current.weekday() != 0:  # 0 = Monday
            current = current - timedelta(days=current.weekday())

        week_count = 1
        while current <= term_config.end_date:
            week_start = current
            week_end = min(week_start + timedelta(days=4), term_config.end_date)  # Monday → Friday

            weekly_records = attendance_records.filter(date__gte=week_start, date__lte=week_end)
            total_present = weekly_records.filter(was_present=True).count()
            total_absent = weekly_records.filter(was_present=False).count()
            total_students_week = total_present + total_absent
            week_attendance = round((total_present / total_students_week) * 100, 1) if total_students_week else 0

            male_students = set(weekly_records.filter(student__sex__iexact='male').values_list('student', flat=True))
            female_students = set(weekly_records.filter(student__sex__iexact='female').values_list('student', flat=True))
            male_scores = [s["avg"] for s in student_rows if getattr(s["student_obj"], "id", None) in male_students and isinstance(s["avg"], (int,float))]
            female_scores = [s["avg"] for s in student_rows if getattr(s["student_obj"], "id", None) in female_students and isinstance(s["avg"], (int,float))]
            male_avg_score = round(sum(male_scores)/len(male_scores), 1) if male_scores else 0
            female_avg_score = round(sum(female_scores)/len(female_scores), 1) if female_scores else 0

            attendance_by_week.append({
                "week_label": f"Wk {week_count}",
                "overall_attendance": week_attendance,
                "male_avg_score": male_avg_score,
                "female_avg_score": female_avg_score,
            })

            current += timedelta(days=7)  # move to next Monday
            week_count += 1

    # Compute individual attendance averages
    for sdata in student_rows:
        stu_records = attendance_records.filter(student=sdata["student_obj"])
        total_present = stu_records.filter(was_present=True).count()
        total_absent = stu_records.filter(was_present=False).count()
        total_days = total_present + total_absent
        sdata["attendance_avg"] = round((total_present / total_days) * 100, 1) if total_days else 0

    # Top performers & needing attention
    top_performers_raw = sorted(
        [s for s in student_rows if isinstance(s["avg"], (int,float)) and s["avg"] >= 70 and s["attendance_avg"] >= 90],
        key=lambda x: x["avg"], reverse=True
    )[:5]

    needing_attention_raw = sorted(
        [s for s in student_rows if (isinstance(s["avg"], (int,float)) and s["avg"] < 45) or (s["attendance_avg"] < 70)],
        key=lambda x: (x["avg"] if isinstance(x["avg"], (int,float)) else 999, x["attendance_avg"])
    )[:5]

    def serialize_short_student(s):
        st = s["student_obj"]
        return {
            "name": s["name"],
            "avg": round(s["avg"], 1) if isinstance(s["avg"], (int,float)) else s["avg"],
            "attendance_avg": round(s["attendance_avg"], 1) if isinstance(s["attendance_avg"], (int,float)) else s["attendance_avg"],
            "student": {
                "id": getattr(st,"id",None),
                "sex": (getattr(st,"sex","") or "").lower(),
                "first_name": getattr(st,"first_name","") or "",
                "last_name": getattr(st,"last_name","") or ""
            }
        }

    top_performers = [serialize_short_student(s) for s in top_performers_raw]
    needing_attention = [serialize_short_student(s) for s in needing_attention_raw]

    # Selected class name
    selected_class_name = "All Classes"
    if selected_class_id != "all":
        try:
            selected_class_obj = next(cls for cls in assigned_classes if str(cls.id) == selected_class_id)
            selected_class_name = selected_class_obj.name
        except StopIteration:
            pass

    # Serialize all students
    serializable_student_rows = []
    for s in student_rows:
        st = s["student_obj"]
        serializable_student_rows.append({
            "name": s["name"],
            "marks": s.get("marks", {}),
            "avg": s.get("avg"),
            "attendance_avg": s.get("attendance_avg", 0),
            "student": {
                "id": getattr(st,"id",None),
                "sex": (getattr(st,"sex","") or "").lower(),
                "first_name": getattr(st,"first_name","") or "",
                "last_name": getattr(st,"last_name","") or ""
            }
        })

    return {
        "student_rows": serializable_student_rows,
        "class_average_row": class_average_row,
        "terms": [selected_term],  # now based on smart term
        "academic_years": [academic_year],
        "selected_year": academic_year,
        "selected_term": selected_term,
        "subjects": subjects,
        "assigned_classes": [{"id": c.id, "name": c.name} for c in assigned_classes],
        "selected_class_id": selected_class_id,
        "selected_class_name": selected_class_name,
        "score_buckets": score_buckets,
        "box_chart_data": box_chart_data,
        "attendance_by_week": attendance_by_week,
        "pass_rate": pass_rate,
        "top_performers": top_performers,
        "needing_attention": needing_attention
    }

@login_required
@require_GET
def class_performance_api(request):
    # ensure the user really has a teacher_profile
    if not hasattr(request.user, "teacher_profile") or request.user.teacher_profile is None:
        return JsonResponse({"error": "Forbidden"}, status=403)
    ctx = get_class_performance_context(request)
    return JsonResponse(ctx, safe=True)


@login_required
@require_GET
def class_performance_analysis(request):
    """
    Returns either:
    - JSON with class performance data (if ?format=json or AJAX/Fetch request)
    - HTML page with pre-populated filters & initial stats
    """
    # Ensure the user is a teacher
    if not hasattr(request.user, "teacher_profile") or request.user.teacher_profile is None:
        if request.GET.get("format") == "json" or request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"error": "Forbidden"}, status=403)
        return HttpResponseForbidden("Forbidden")

    # Build the context
    ctx = get_class_performance_context(request)

    # Detect if JSON was requested
    wants_json = (
        request.GET.get("format") == "json"
        or request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in request.META.get("HTTP_ACCEPT", "")
    )

    if wants_json:
        return JsonResponse(ctx, safe=True)

    # Render HTML with context for filters + initial data
    return render(request, "teacher/class_performance_analysis.html", ctx)


@login_required
def download_class_performance_pdf(request):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=120, bottomMargin=50)
    elements = []
    styles = getSampleStyleSheet()

    subtitle_style = styles['Heading4']
    small_header_style = ParagraphStyle(name="SmallHeader", fontSize=8, leading=10, alignment=1)
    small_cell_style = ParagraphStyle(name="SmallCell", fontSize=8, leading=9, alignment=1)
    left_cell_style = ParagraphStyle(name="LeftCell", fontSize=8, leading=9, alignment=0)

    # ✅ Get context
    context = get_class_performance_context(request)
    year = context['selected_year']
    term = context['selected_term']
    subject_list = context["subjects"]
    performance_rows = context['student_rows']
    term_trend = context['term_trend']
    academic_trend = context['academic_trend']
    score_buckets = context['score_buckets']
    group_label = context.get("selected_class_name", "All Classes")

    school_name = f"School: {request.user.school.name}"

    # --- Compute Subject Averages
    subject_totals = {subject: 0 for subject in subject_list}
    subject_counts = {subject: 0 for subject in subject_list}

    for row in performance_rows:
        for subject in subject_list:
            mark = row["marks"].get(subject)
            if isinstance(mark, (int, float)):
                subject_totals[subject] += mark
                subject_counts[subject] += 1

    subject_averages = {
        subject: round(subject_totals[subject] / subject_counts[subject], 1)
        if subject_counts[subject] > 0 else "-"
        for subject in subject_list
    }

    # --- Student Table
    elements.append(Paragraph("Student Performance", subtitle_style))
    header_row = [Paragraph("Student Name", small_header_style)] + [
        Paragraph(subject, small_header_style) for subject in subject_list
    ] + [Paragraph("Average", small_header_style)]
    table_data = [header_row]

    for row in performance_rows:
        row_data = [Paragraph(row["name"], left_cell_style)]
        for subject in subject_list:
            mark = row["marks"].get(subject, "-")
            row_data.append(Paragraph(str(mark), small_cell_style))
        row_data.append(Paragraph(str(row["avg"]), small_cell_style))
        table_data.append(row_data)

    avg_row = [Paragraph("Subject Average", small_header_style)]
    for subject in subject_list:
        mark = subject_averages.get(subject, "-")
        avg_row.append(Paragraph(str(mark), small_cell_style))
    avg_row.append(Paragraph("-", small_cell_style))
    table_data.append(avg_row)

    max_subjects = len(subject_list)
    available_width = A4[0] - 100
    col_widths = [120] + [available_width / (max_subjects + 1)] * max_subjects + [50]

    student_table = Table(table_data, colWidths=col_widths, repeatRows=1)
    student_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, len(table_data) - 1), (-1, len(table_data) - 1), 'Helvetica-Bold'),
        ('BACKGROUND', (0, len(table_data) - 1), (-1, len(table_data) - 1), colors.HexColor("#f9f9f9")),
    ]))
    elements.extend([student_table, Spacer(1, 10)])

    # --- Score Buckets
    elements.append(Paragraph("Score Distribution", subtitle_style))
    bucket_table_data = [
        ["Score Range", "Number of Students"],
        *[[range_, score_buckets[range_]] for range_ in [
            "90-100", "80-89", "70-79", "60-69", "55-59", "50-54", "45-49", "40-44", "0-39"
        ]]
    ]
    bucket_table = Table(bucket_table_data, colWidths=[120, 120])
    bucket_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([bucket_table, Spacer(1, 2)])

    drawing = Drawing(400, 180)
    bar = VerticalBarChart()
    bar.x = 50
    bar.y = 30
    bar.height = 120
    bar.width = 300
    bar.data = [[score_buckets[range_] for range_ in [
        "90-100", "80-89", "70-79", "60-69", "55-59", "50-54", "45-49", "40-44", "0-39"
    ]]]
    bar.categoryAxis.categoryNames = ['90-100', '80-89', '70-79', '60-69', '55-59', '50-54', '45-49', '40-44', '0-39']
    bar.barWidth = 15
    bar.strokeColor = colors.black
    bar.valueAxis.valueMin = 0
    bar.bars[0].fillColor = colors.HexColor("#4a90e2")
    drawing.add(bar)
    elements.extend([Paragraph("Bar Chart", subtitle_style), drawing, Spacer(1, 0)])

    # --- Trends
    elements.append(Paragraph("Termly Performance Trend", subtitle_style))
    term_data = [list(term_trend.keys()), list(term_trend.values())]
    term_table = Table(term_data, colWidths=[100] * len(term_data[0]))
    term_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([term_table, Spacer(1, 2)])

    elements.append(Paragraph("Yearly Performance Trend", subtitle_style))
    year_data = [list(academic_trend.keys()), list(academic_trend.values())]
    year_table = Table(year_data, colWidths=[100] * len(year_data[0]))
    year_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
    ]))
    elements.extend([year_table, Spacer(1, 2)])

    # --- Header and Footer
    def draw_custom_header(c, school_name, class_group_name, academic_year, term):
        page_width, page_height = A4
        banner_color = colors.HexColor("#f2f2f2")
        text_color = colors.black

        c.setFillColor(banner_color)
        c.rect(0, page_height - 60, page_width, 60, fill=1, stroke=0)
        c.setFillColor(text_color)
        c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(page_width / 2, page_height - 35, "Class Performance Report")

        c.setFont("Helvetica", 12)
        c.drawCentredString(page_width / 2, page_height - 52, school_name)

        c.setFillColor(banner_color)
        c.rect(0, page_height - 85, page_width, 25, fill=1, stroke=0)
        c.setFillColor(text_color)
        c.setFont("Helvetica-Bold", 10)
        info_text = f"Class: {class_group_name}    |    Academic Year: {academic_year}    |    Term: {term}"
        c.drawCentredString(page_width / 2, page_height - 70, info_text)

    def draw_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont('Helvetica', 9)
        canvas.drawCentredString(A4[0] / 2, 30, f"Page {doc.page}")
        canvas.restoreState()

    # --- Build PDF
    doc.build(
        elements,
        onFirstPage=lambda c, d: [draw_custom_header(c, school_name, group_label, year, term), draw_footer(c, d)],
        onLaterPages=draw_footer
    )

    buffer.seek(0)
    safe_class = group_label.replace(" ", "")
    safe_year = str(year).replace("/", "_")
    filename = f"{safe_class}_Class_Performance_{safe_year}_{term}.pdf"

    response = HttpResponse(buffer, content_type="application/pdf")
    response["Content-Disposition"] = f"attachment; filename={filename}"
    return response



#---------------UPLOAD RESULTS----------------------------
def upload_results(request):
    return render(request, 'teacher/upload_results.html')


def can_teacher_upload_result(teacher, class_group, subject):
    # ✅ Check if teacher is the class teacher for the class
    is_class_teacher = ClassTeacher.objects.filter(
        teacher=teacher,
        assigned_class=class_group
    ).exists()

    if is_class_teacher:
        return True  # ✅ Class teachers can upload results for any subject in their class

    # ✅ Check if teacher is assigned to the subject in this class
    is_subject_teacher = SubjectTeacher.objects.filter(
        teacher=teacher,
        subject=subject,
        assigned_classes__id=class_group.id
    ).exists()

    return is_subject_teacher  # ✅ Only if subject + class match

@login_required
def manual_upload_result(request):
    """Manually uploads a single result entry with detailed CA and Exam breakdown."""
    if request.method != "POST":
        return JsonResponse({"error": "Invalid request method"}, status=405)

    form = ResultUploadForm(request.POST)
    if not form.is_valid():
        return JsonResponse({"error": "Invalid form submission", "details": form.errors}, status=400)

    subject = form.cleaned_data["subject"]
    class_group = form.cleaned_data["class_group"]
    student = form.cleaned_data["student"]  # <- use "student" here
    academic_year = form.cleaned_data["academic_year"]
    term = form.cleaned_data["term"]

    # Breakdown fields
    cat1 = form.cleaned_data.get("cat1", 0)
    project_work = form.cleaned_data.get("project_work", 0)
    cat2 = form.cleaned_data.get("cat2", 0)
    group_work = form.cleaned_data.get("group_work", 0)
    exam_score = form.cleaned_data.get("exam_score", 0)

    teacher = request.user.teacher_profile

    # 🔒 Permission check
    if not can_teacher_upload_result(teacher, class_group, subject):
        return JsonResponse({"error": "Unauthorized: You are not allowed to upload results for this subject."}, status=403)

    # Check if student is in the selected class for the academic year
    is_in_class = StudentClassHistory.objects.filter(
        student=student,
        class_group=class_group,
        academic_year=academic_year
    ).exists()
    
    if not is_in_class:
        return JsonResponse({
            "error": f"Student {student.full_name()} is not in {class_group.name} for {academic_year}"
        }, status=400)

    # 🧮 Compute derived values
    try:
        total_ca = float(cat1) + float(project_work) + float(cat2) + float(group_work)
        ca_50 = round((total_ca / 100) * 50, 2)
        exam_50 = round((float(exam_score) / 100) * 50, 2)
        final_mark = round(ca_50 + exam_50, 2)
    except Exception:
        return JsonResponse({"error": "Invalid numerical inputs in assessment breakdown."}, status=400)

    # 🔄 Check for existing result to prevent duplicate uploads
    existing_result = Result.objects.filter(
        academic_year=academic_year,
        class_group=class_group,
        subject=subject,
        term=term,
        student=student
    ).first()

    if existing_result:
        return JsonResponse({
            "error": "Result already exists for this student in this subject, term, and academic year. No changes were made."
        }, status=409)  # 409 = Conflict

    # ✅ Save result
    Result.objects.create(
        academic_year=academic_year,
        class_group=class_group,
        subject=subject,
        term=term,
        student=student,
        teacher=request.user,
        school=request.user.school,
        circuit=request.user.circuit,
        district=request.user.district,
        status="Pending",
        cat1=cat1,
        project_work=project_work,
        cat2=cat2,
        group_work=group_work,
        total_ca=total_ca,
        ca_50=ca_50,
        exam_score=exam_score,
        exam_50=exam_50,
        final_mark=final_mark
    )

    return JsonResponse({
        "message": f"{student.first_name} {student.last_name} ({subject.name} - {class_group.name}) result uploaded successfully."
    }, status=201)


@login_required
def bulk_upload_results(request):
    """Handles bulk upload of results from CSV/XLSX."""
    if request.method != "POST":
        return JsonResponse({"error": "Invalid request method"}, status=405)

    file = request.FILES.get("file")
    if not file:
        return JsonResponse({"error": "No file uploaded"}, status=400)

    # Read CSV or Excel
    try:
        if file.name.endswith(".csv"):
            df = pd.read_csv(file, dtype=str)
        elif file.name.endswith((".xls", ".xlsx")):
            df = pd.read_excel(file, dtype=str)
        else:
            return JsonResponse({"error": "Invalid file format. Please upload CSV or Excel."}, status=400)
    except Exception as e:
        return JsonResponse({"error": f"Failed to read file: {str(e)}"}, status=400)

    errors = []
    valid_results = []

    valid_years = {f"{year}/{year+1}" for year in range(2020, 2050)}
    valid_terms = {"Term 1", "Term 2", "Term 3"}

    teacher = request.user.teacher_profile
    teacher_school = request.user.school
    teacher_circuit = request.user.circuit
    teacher_district = request.user.district

    # Cache existing students by ID
    existing_students_cache = {
        str(s.id): s for s in Student.objects.filter(school=teacher_school)
    }

    # Cache students by full name with admission number for validation
    students_by_full_name = {}
    for s in Student.objects.filter(school=teacher_school):
        full_name = f"{s.last_name or ''} {s.first_name or ''} {s.middle_name or ''} ({s.admission_number or ''})".strip()
        students_by_full_name[full_name] = s

    for index, row in df.iterrows():
        student_full_name = str(row.get("Student Name") or "").strip()  # Full name with admission number
        class_name = str(row.get("Class") or "").strip()
        subject_name = str(row.get("Subject") or "").strip()
        academic_year = str(row.get("Academic Year") or "").strip()
        term = str(row.get("Term") or "").strip()

        # Handle numerical values
        try:
            cat1 = float(row.get("CAT1", 0))
            project_work = float(row.get("Project Work", 0))
            cat2 = float(row.get("CAT2", 0))
            group_work = float(row.get("Group Work", 0))
            exam_score = float(row.get("Exam Score", 0))
        except ValueError:
            errors.append({"row": index + 1, "error": "Scores must be numeric."})
            continue

        total_ca = cat1 + project_work + cat2 + group_work
        ca_50 = round(total_ca * 0.5, 2)
        exam_50 = round(exam_score * 0.5, 2)
        final_mark = round(ca_50 + exam_50, 2)

        # Validate core fields
        if not all([student_full_name, class_name, subject_name, academic_year, term]):
            errors.append({"row": index + 1, "error": "Missing required fields."})
            continue

        if academic_year not in valid_years:
            errors.append({"row": index + 1, "error": f"Invalid academic year: {academic_year}."})
            continue

        if term not in valid_terms:
            errors.append({"row": index + 1, "error": f"Invalid term: {term}."})
            continue

        # Get student from full name with admission number
        student = students_by_full_name.get(student_full_name)
        if not student:
            errors.append({"row": index + 1, "error": f"Student '{student_full_name}' not found."})
            continue

        class_group_queryset = ClassGroup.objects.select_related("department").filter(
            name=class_name,
            school=teacher_school
        )

        if class_group_queryset.count() == 1:
            class_group = class_group_queryset.first()
        elif class_group_queryset.count() > 1:
            errors.append({"row": index + 1, "error": f"Multiple class groups found for '{class_name}'."})
            continue
        else:
            errors.append({"row": index + 1, "error": f"Class '{class_name}' not found in your school."})
            continue

        if not class_group.department or class_group.department not in teacher_school.department.all():
            errors.append({
                "row": index + 1,
                "error": f"Invalid class: the department of class '{class_name}' is not in your school."
            })
            continue

        # Check if student is in the selected class for the academic year
        is_in_class = StudentClassHistory.objects.filter(
            student=student,
            class_group=class_group,
            academic_year=academic_year
        ).exists()
        
        if not is_in_class:
            errors.append({
                "row": index + 1,
                "error": f"Student {student_full_name} is not in {class_name} for {academic_year}"
            })
            continue

        matched_subjects = Subject.objects.filter(name__iexact=subject_name)
        subject = next((s for s in matched_subjects if class_group.department in s.department.all()), None)

        if not subject:
            errors.append({
                "row": index + 1,
                "error": f"Subject '{subject_name}' is not offered in this class's department."
            })
            continue

        if not can_teacher_upload_result(teacher, class_group, subject):
            errors.append({
                "row": index + 1,
                "error": f"You are not authorized to upload results for {subject_name} for this {class_name}."
            })
            continue

        if not (0 <= final_mark <= 100):
            errors.append({"row": index + 1, "error": "Final mark must be between 0 and 100."})
            continue

        # Duplicate check
        if Result.objects.filter(
            academic_year=academic_year,
            term=term,
            subject=subject,
            class_group=class_group,
            student=student
        ).exists():
            errors.append({
                "row": index + 1,
                "error": f"Duplicate result: {student_full_name} already has a result for {subject_name}, {term}, {academic_year}."
            })
            continue

        # Add to bulk list
        valid_results.append(
            Result(
                academic_year=academic_year,
                class_group=class_group,
                subject=subject,
                term=term,
                student=student,
                cat1=cat1,
                project_work=project_work,
                cat2=cat2,
                group_work=group_work,
                total_ca=total_ca,
                ca_50=ca_50,
                exam_score=exam_score,
                exam_50=exam_50,
                final_mark=final_mark,
                teacher=request.user,
                school=teacher_school,
                circuit=teacher_circuit,
                district=teacher_district,
                status="Pending"
            )
        )

    # Save and return result
    if valid_results:
        inserted_results = Result.objects.bulk_create(valid_results)

        for result in inserted_results:
            StudentMark.objects.update_or_create(
                student=result.student,
                subject=result.subject,
                academic_year=result.academic_year,
                term=result.term,
                class_group=result.class_group,
                defaults={"mark": result.final_mark}
            )

        first = inserted_results[0]
        return JsonResponse({
            "message": f"{first.subject.name} - {first.class_group.name} results uploaded successfully.",
            "errors": [f"Row {e['row']}: {e['error']}" for e in errors]
        }, status=201)

    return JsonResponse({
        "message": "No results were uploaded due to errors.",
        "errors": [f"Row {e['row']}: {e['error']}" for e in errors]
    }, status=400)




@login_required
def download_result_template(request, class_id, subject_id, academic_year, term):
    """Generates a dynamic Excel template with teal headers and auto-fit columns."""
    file_format = request.GET.get("file_format", "xlsx")  # Only xlsx for formatting

    # Academic year formatting
    try:
        academic_year_int = int(academic_year)
        formatted_academic_year = f"{academic_year_int}/{academic_year_int + 1}"
    except ValueError:
        return JsonResponse({"error": "Invalid academic year format"}, status=400)

    # Term mapping
    TERM_MAPPING = {"1": "Term 1", "2": "Term 2", "3": "Term 3"}
    term_name = TERM_MAPPING.get(str(term))
    if not term_name:
        return JsonResponse({"error": "Invalid term code"}, status=400)

    # Fetch class and subject
    try:
        class_group = ClassGroup.objects.select_related("department").get(id=class_id)
        subject = Subject.objects.get(id=subject_id, department=class_group.department)
    except (ClassGroup.DoesNotExist, Subject.DoesNotExist):
        return JsonResponse({"error": "Invalid class or subject"}, status=400)

    # Permission check
    teacher = request.user.teacher_profile
    if not can_teacher_upload_result(teacher, class_group, subject):
        return JsonResponse({"error": "Unauthorized"}, status=403)

    # Get students
    student_ids = StudentClassHistory.objects.filter(
        class_group_id=class_id,
        academic_year=formatted_academic_year,
    ).values_list("student_id", flat=True)

    students = Student.objects.filter(id__in=student_ids).order_by(
        Coalesce(F("last_name"), Value("")),
        Coalesce(F("first_name"), Value("")),
        Coalesce(F("middle_name"), Value(""))
    )

    headers = ["Student Name", "Class", "Subject", "Academic Year", "Term",
               "CAT1", "Project Work", "CAT2", "Group Work", "Exam Score"]

    # Prepare data
    template_data = [
        [
            f"{s.last_name or ''} {s.first_name or ''} {s.middle_name or ''} ({s.admission_number or ''})".strip(),
            class_group.name,
            subject.name,
            formatted_academic_year,
            term_name,
            "", "", "", "", ""
        ]
        for s in students
    ]

    # Filename
    safe_class = slugify(class_group.name)
    safe_subject = slugify(subject.name)
    safe_year = formatted_academic_year.replace("/", "-")
    safe_term = slugify(term_name)
    filename = f"{safe_class}_{safe_year}_{safe_term}_{safe_subject}_result_upload_template.xlsx"

    # Create workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Results Template"

    # Header formatting
    header_fill = PatternFill(start_color="008080", end_color="008080", fill_type="solid")  # Teal
    header_font = Font(color="FFFFFF", bold=True)  # White and bold

    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)
        cell.fill = header_fill
        cell.font = header_font

    # Write student rows
    for row in template_data:
        ws.append(row)

    # Auto-fit columns
    for col in ws.columns:
        max_length = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            if cell.value:
                max_length = max(max_length, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = max_length + 2  # extra padding

    # Send file
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


#------------------ RESULT MANAGEMENT -------------------

@login_required
def view_uploaded_files(request):
    teacher = request.user

    files_qs = (
        Result.objects
        .filter(teacher=teacher)
        .values(
            "academic_year",
            "term",
            "subject__id",
            "subject__name",
            "class_group__id",
            "class_group__name",
            "status"  # ✅ Include status here
        )
        .annotate(
            total_entries=Count("id"),
            latest_upload=Max("submitted_at")
        )
        .order_by("-latest_upload")
    )

    files = []
    for f in files_qs:
        academic_year = f["academic_year"]
        term = f["term"]
        f["year_slug"] = academic_year.replace("/", "-") if academic_year else ""
        f["term_slug"] = slugify(term) if term else ""
        files.append(f)

    paginator = Paginator(files, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "teacher/result_management.html", {"page_obj": page_obj})


@login_required
def view_result_entries(request, year, term, subject_id, class_id):
    teacher = request.user
    year = str(year).replace('-', '/')
    term = term.replace('-', ' ').title()

    results = Result.objects.filter(
        teacher=teacher,
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id
    ).select_related("student", "subject", "class_group")

    if not results.exists():
        return render(request, "teacher/view_result.html", {
            "results": [],
            "subject": None,
            "class_group": None,
            "year": year,
            "term": term
        })

    subject = results[0].subject
    class_group = results[0].class_group

    # Sort results by final_mark for ranking
    ranked_results = sorted(results, key=lambda r: r.final_mark or 0, reverse=True)

    entries = []
    for index, result in enumerate(ranked_results):
        mark = result.final_mark or 0

        if 90 <= mark <= 100:
            remark = "Distinction"
        elif 80 <= mark < 90:
            remark = "Excellent"
        elif 70 <= mark < 80:
            remark = "Very Good"
        elif 60 <= mark < 70:
            remark = "Good"
        elif 55 <= mark < 60:
            remark = "Credit"
        elif 50 <= mark < 55:
            remark = "Pass"
        elif 45 <= mark < 50:
            remark = "Weak Pass"
        elif 39 <= mark < 45:
            remark = "Unsatisfactory"
        else:
            remark = "Fail"


        entries.append({
            "result": result,
            "total_ca": result.total_ca,
            "ca_50": result.ca_50,
            "exam_50": result.exam_50,
            "final_mark": result.final_mark,
            "position": index + 1,
            "remark": remark
        })

    read_only = results.first().status == "Submitted"

    return render(request, "teacher/view_result.html", {
        "results": entries,
        "subject": subject,
        "class_group": class_group,
        "year": year,
        "term": term,
        "read_only": read_only
    })

@require_http_methods(["DELETE"])
@login_required
def delete_result_file(request, year, term, subject_id, class_id):
    teacher = request.user

    # Convert year to string first
    year = str(year)
    if year.isdigit() and len(year) == 8:
        year = f"{year[:4]}/{year[4:]}"
    else:
        year = year.replace('-', '/')

    term = term.replace('-', ' ').title()

    print(f"📌 [DEBUG] Deleting for: year={year}, term={term}, subject_id={subject_id}, class_id={class_id}")

    results_to_delete = Result.objects.filter(
        teacher=teacher,
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id
    )

    if not results_to_delete.exists():
        return JsonResponse({"message": "No matching results found."}, status=404)

    # 🔒 Lock check
    if results_to_delete.filter(status="Submitted").exists():
        return JsonResponse({"error": "These results are locked and cannot be deleted."}, status=403)

    class_name = results_to_delete.first().class_group.name
    subject_name = results_to_delete.first().subject.name

    student_ids = list(results_to_delete.values_list("student_id", flat=True))
    print(f"🎯 [DEBUG] Deleting {results_to_delete.count()} Result(s) for students: {student_ids}")

    StudentMark.objects.filter(
        student_id__in=student_ids,
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id
    ).delete()

    results_to_delete.delete()

    return JsonResponse({
        "message": f"{class_name} {subject_name} results deleted successfully."
    })


@require_POST
@login_required
def delete_result_entry(request, result_id):
    if request.POST.get("action") != "delete":
        return JsonResponse({"error": "Invalid action"}, status=400)

    teacher = request.user

    result = get_object_or_404(Result, id=result_id, teacher=teacher)

    # 🔒 Lock check
    if result.status == "Submitted":
        return JsonResponse({"error": "This result is locked and cannot be deleted."}, status=403)

    student_name = getattr(result.student, "full_name", str(result.student))
    subject_name = result.subject.name

    StudentMark.objects.filter(
        academic_year=result.academic_year,
        term=result.term,
        subject=result.subject,
        class_group=result.class_group,
        student=result.student
    ).delete()

    result.delete()

    return JsonResponse({
        "message": f"{student_name} {subject_name} result deleted successfully."
    })


#----------------STUDENT REGISTRATION ---------------------

@login_required
def student_registration(request):
    teacher = request.user.teacher_profile
    class_teacher_links = ClassTeacher.objects.filter(teacher=teacher).select_related('assigned_class')
    assigned_classes = [ct.assigned_class for ct in class_teacher_links]

    return render(request, 'teacher/student_registration.html', {
        'class_groups': assigned_classes
    })


@login_required
def manual_upload_student(request):
    if request.method != "POST":
        return JsonResponse({"error": "Invalid request method."}, status=405)

    data = request.POST
    errors = {}

    required_fields = ["first_name", "last_name", "admission_number", "sex", "class_group_id", "academic_year"]

    for field in required_fields:
        if not data.get(field):
            errors[field] = "This field is required."

    # Check admission number uniqueness
    if Student.objects.filter(admission_number=data.get("admission_number")).exists():
        errors["admission_number"] = "Admission number already exists."

    # Validate class group
    try:
        class_group = ClassGroup.objects.get(id=data.get("class_group_id"), school=request.user.school)
    except ClassGroup.DoesNotExist:
        errors["class_group_id"] = "Invalid class group."

    if errors:
        return JsonResponse({"success": False, "errors": errors}, status=400)

    # Create student
    student = Student.objects.create(
        first_name=data.get("first_name"),
        middle_name=data.get("middle_name", ""),
        last_name=data.get("last_name"),
        date_of_birth=data.get("date_of_birth") or None,
        sex=data.get("sex"),
        admission_number=data.get("admission_number"),
        parent_contact=data.get("parent_contact", "").strip(),
        school=request.user.school,
        circuit=request.user.circuit,
        district=request.user.district
    )

    # Mark previous class history as not current (precautionary)
    StudentClassHistory.objects.filter(student=student).update(is_current=False)

    # Add class history
    StudentClassHistory.objects.create(
        student=student,
        class_group=class_group,
        academic_year=data.get("academic_year"),
        is_current=True
    )

    return JsonResponse({"success": True, "message": "Student registered successfully!"})


@login_required
def bulk_upload_students(request):
    if request.method == "POST" and request.FILES.get("file"):
        file = request.FILES["file"]
        ext = os.path.splitext(file.name)[1].lower()

        if ext not in [".csv", ".xls", ".xlsx"]:
            return JsonResponse({"success": False, "error": "Invalid file type!"}, status=400)

        file_path = default_storage.save(f"uploads/{file.name}", file)

        try:
            if ext == ".csv":
                df = pd.read_csv(default_storage.path(file_path))
            else:
                df = pd.read_excel(default_storage.path(file_path))
        except Exception as e:
            return JsonResponse({"success": False, "error": "Could not read file."}, status=400)

        if df is None:
            return JsonResponse({"success": False, "error": "Could not read file."}, status=400)

        try:
            created, skipped = process_bulk_students(df, request.user)
        except Exception as e:
            return JsonResponse({"success": False, "error": f"Processing error: {str(e)}"}, status=500)

        response = {
            "success": True,
            "message": f"{created} students uploaded successfully!",
            "skipped_entries": skipped
        }
        if skipped:
            response["warning"] = "Some rows were skipped due to errors."
        return JsonResponse(response)

    return JsonResponse({"success": False, "error": "Invalid request"}, status=400)


def process_bulk_students(df, user):
    required_columns = ["First Name", "Last Name", "Admission Number", "Sex", "Class"]

    column_aliases = {
        "Date of Birth": ["Date of Birth", "DOB", "dob", "Birth Date", "DateOfBirth"],
        "Parent Contact": ["Parent Contact", "Parent Phone", "Contact", "Phone"],
        "Academic Year": ["Academic Year", "Year", "Session"]
    }

    def find_column(possible_names):
        for name in possible_names:
            if name in df.columns:
                return name
        return None

    dob_column = find_column(column_aliases["Date of Birth"])
    parent_contact_column = find_column(column_aliases["Parent Contact"])
    academic_year_column = find_column(column_aliases["Academic Year"])

    if not dob_column:
        return 0, ["Missing Date of Birth column in file"]

    df = df.fillna("")
    created = 0
    skipped = []

    for idx, row in df.iterrows():
        row_number = idx + 2

        if not all(row.get(col) for col in required_columns):
            skipped.append(f"Row {row_number}: Missing required fields.")
            continue

        if Student.objects.filter(admission_number=row["Admission Number"]).exists():
            skipped.append(f"Row {row_number}: Duplicate admission number ({row['Admission Number']}).")
            continue

        try:
            class_group = ClassGroup.objects.get(name=row["Class"], school=user.school)
        except ClassGroup.DoesNotExist:
            skipped.append(f"Row {row_number}: Invalid class group ({row['Class']}).")
            continue

        dob = parse_excel_date(row[dob_column])
        if dob is None and row[dob_column]:
            skipped.append(f"Row {row_number}: Invalid date format for Date of Birth.")
            continue

        parent_contact = str(row.get(parent_contact_column, "")).strip() if parent_contact_column else ""
        academic_year = str(row.get(academic_year_column, "")).strip() if academic_year_column else ""

        if not academic_year:
            skipped.append(f"Row {row_number}: Missing academic year.")
            continue

        student = Student.objects.create(
            first_name=row["First Name"],
            middle_name=row.get("Middle Name", ""),
            last_name=row["Last Name"],
            date_of_birth=dob,
            sex=row.get("Sex"),
            admission_number=row["Admission Number"],
            parent_contact=parent_contact,
            school=user.school,
            circuit=user.circuit,
            district=user.district
        )

        StudentClassHistory.objects.filter(student=student).update(is_current=False)

        StudentClassHistory.objects.create(
            student=student,
            class_group=class_group,
            academic_year=academic_year,
            is_current=True
        )

        created += 1

    return created, skipped


def parse_excel_date(value):
    try:
        if pd.isna(value) or str(value).strip() == "":
            return None

        if isinstance(value, (datetime.date, datetime.datetime)):
            if isinstance(value, datetime.datetime):
                return value.date()
            return value
            
        value_str = str(value).strip()
        
        if " " in value_str:
            date_part = value_str.split(" ")[0]
            try:
                year, month, day = map(int, date_part.split("-"))
                return datetime.date(year, month, day)
            except (ValueError, IndexError):
                pass
                
        try:
            parsed_date = parser.parse(value_str, dayfirst=False)
            return parsed_date.date()
        except:
            return None
            
    except Exception:
        return None


def download_student_template(request, file_format, academic_year, class_id):
    academic_year = academic_year.replace("-", "/")
    count = int(request.GET.get("count", 1))

    try:
        class_group = ClassGroup.objects.get(id=class_id)
    except ClassGroup.DoesNotExist:
        return HttpResponse("Invalid class ID", status=404)

    class_name = class_group.name.replace(" ", "_")
    filename = f"{academic_year}_{class_name}_students_bulk_upload"

    # 👇 Friendly headers
    headers = [
        "First Name", "Middle Name", "Last Name", "Date of Birth",
        "Sex", "Admission Number", "Parent Contact", "Academic Year", "Class"
    ]

    if file_format == "excel":
        response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Student Template"

        # Add headers
        sheet.append(headers)

        # 🎨 Style header row
        header_fill = PatternFill(start_color="008080", end_color="008080", fill_type="solid")  # Teal
        header_font = Font(color="FFFFFF", bold=True)  # White bold text
        for col_num, _ in enumerate(headers, 1):
            cell = sheet.cell(row=1, column=col_num)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        # Add 'count' number of rows with placeholders
        for row in range(2, count + 2):
            sheet.append(["", "", "", None, "", "", "", academic_year, class_group.name])

            # ✅ Date of Birth column (D) -> Force YYYY-MM-DD
            dob_cell = sheet.cell(row=row, column=4)
            dob_cell.number_format = "yyyy-mm-dd"

            # ✅ Sex column (E) -> Center align
            sex_cell = sheet.cell(row=row, column=5)
            sex_cell.alignment = Alignment(horizontal="center")

            # ✅ Parent Contact column (G) -> Text format (preserve leading 0)
            parent_cell = sheet.cell(row=row, column=7)
            parent_cell.number_format = "@"

        # 📌 Add dropdown validation for 'Sex' (Column E)
        dv_sex = DataValidation(type="list", formula1='"Male,Female"', allow_blank=True)
        dv_sex.prompt = "Select either Male or Female"
        dv_sex.error = "Invalid sex. Choose from the dropdown."
        sheet.add_data_validation(dv_sex)
        dv_sex.add(f"E2:E{count+1}")

        # 📌 Add date validation for 'Date of Birth' (Column D)
        dv_date = DataValidation(
            type="date",
            operator="between",
            formula1="1900-01-01",
            formula2="2100-12-31",
            allow_blank=True
        )
        dv_date.prompt = "Enter a valid date (YYYY-MM-DD)"
        dv_date.error = "Invalid date format. Use YYYY-MM-DD."
        sheet.add_data_validation(dv_date)
        dv_date.add(f"D2:D{count+1}")

        # 📏 Auto-fit column widths
        for col_num, header in enumerate(headers, 1):
            col_letter = get_column_letter(col_num)
            max_length = len(header)
            for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row, min_col=col_num, max_col=col_num):
                for cell in row:
                    if cell.value:
                        max_length = max(max_length, len(str(cell.value)))
            sheet.column_dimensions[col_letter].width = max_length + 2

        # 📌 Freeze header row
        sheet.freeze_panes = "A2"

        workbook.save(response)
        return response

    elif file_format == "csv":
        import csv
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'

        writer = csv.writer(response)
        writer.writerow(headers)

        for _ in range(count):
            writer.writerow(["", "", "", "YYYY-MM-DD", "Male/Female", "", "", academic_year, class_group.name])

        return response

    return HttpResponse("Invalid file format", status=400)



#---------------------- TEACHER ATTENDANCE -------------------------

@login_required
def student_attendance_summary(request):
    teacher = request.user.teacher_profile
    school = teacher.school

    # Load academic year + term options (auto-selected)
    filter_options = json.loads(get_available_terms(request).content)
    selected_year = filter_options["selected_academic_year"]
    selected_term = filter_options["selected_term"]

    # Get class filter
    class_id = request.GET.get("class_id")

    # Assigned classes for the teacher
    class_ids = ClassTeacher.objects.filter(teacher=teacher).values_list("assigned_class_id", flat=True)
    assigned_classes = ClassGroup.objects.filter(id__in=class_ids)

    # Base attendance queryset
    attendance_query = StudentAttendance.objects.filter(
        class_id__in=assigned_classes,
        academic_year=selected_year,
        term=selected_term
    )

    # Filter by specific class if provided
    selected_class_name = ""
    if class_id and class_id.isdigit():
        attendance_query = attendance_query.filter(class_id_id=class_id)
        try:
            selected_class_name = ClassGroup.objects.get(id=class_id).name
        except ClassGroup.DoesNotExist:
            selected_class_name = ""

    # Total distinct days attendance was marked
    total_days_marked = attendance_query.values("date").distinct().count()

    # Attendance per student
    attendance_counts = (
        attendance_query
        .values(
            "student__id",
            "student__first_name",
            "student__last_name",
            "class_id__name"
        )
        .annotate(
            present_days=Count("id", filter=Q(was_present=True)),
            absent_days=Count("id", filter=Q(was_present=False))
        )
        .order_by("student__last_name", "student__first_name")
    )

    context = {
        "attendance_counts": attendance_counts,
        "academic_years": filter_options["academic_years"],
        "terms": filter_options["terms"],
        "assigned_classes": assigned_classes,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "selected_class_id": int(class_id) if class_id and class_id.isdigit() else "",
        "selected_class_name": selected_class_name,
        "total_days_marked": total_days_marked,
    }

    return render(request, "teacher/student_attendance_summary.html", context)




@require_http_methods(["GET", "POST"])
def mark_attendance(request):
    teacher = request.user.teacher_profile
    today = localdate()  # Ghana time

    # Load academic year + term options
    filter_options = json.loads(get_available_terms(request).content)
    valid_years = filter_options.get("academic_years", [])
    valid_terms = filter_options.get("terms", [])

    # Auto-detect current term/year
    if request.method == "GET":
        academic_year = request.GET.get("academic_year", "").strip()
        selected_term = request.GET.get("term", "").strip()

        if not academic_year or academic_year not in valid_years or not selected_term or selected_term not in valid_terms:
            # Determine current term based on today's date
            today_term = TermConfig.objects.filter(
                school=teacher.school,
                start_date__lte=today,
                end_date__gte=today
            ).order_by('-start_date').first()

            if today_term:
                academic_year = today_term.academic_year
                selected_term = today_term.term
            else:
                # Fallback: last past term
                last_term = TermConfig.objects.filter(
                    school=teacher.school,
                    end_date__lt=today
                ).order_by('-end_date').first()
                if last_term:
                    academic_year = last_term.academic_year
                    selected_term = last_term.term
                else:
                    # Use defaults if nothing exists
                    academic_year = filter_options.get("selected_academic_year")
                    selected_term = valid_terms[0]

    else:  # POST
        academic_year = request.POST.get("academic_year")
        selected_term = request.POST.get("term")

    academic_year = academic_year if academic_year in valid_years else filter_options.get("selected_academic_year")
    selected_term = selected_term if selected_term in valid_terms else valid_terms[0]

    # Classes assigned to this teacher
    class_ids = ClassTeacher.objects.filter(teacher=teacher).values_list("assigned_class_id", flat=True)
    assigned_classes = ClassGroup.objects.filter(id__in=class_ids).order_by('name')

    if request.method == "POST":
        class_id = request.POST.get("class_id")
        student_ids = request.POST.getlist("student_id[]")

        # Attendance validations (weekday, time, term not over, duplicate)
        if today.weekday() >= 5:  # Sat/Sun
            messages.error(request, "Attendance can only be marked Monday to Friday.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        now = localtime().time()
        if not (time(7,45) <= now <= time(15,0)):
            messages.error(request, "Attendance can only be marked between 7:45am and 3:00pm.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        try:
            term_config = TermConfig.objects.get(
                academic_year=academic_year,
                term=selected_term,
                school=teacher.school
            )
        except TermConfig.DoesNotExist:
            messages.error(request, "Term configuration not found for the selected academic year and term.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        if today > term_config.end_date:
            messages.error(request, f"Attendance cannot be marked. {selected_term} is over.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        if StudentAttendance.objects.filter(class_id_id=class_id, date=today, academic_year=academic_year, term=selected_term).exists():
            messages.error(request, "Attendance has already been marked for this class today.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        # Validate every student has a status
        missing_students = [sid for sid in student_ids if f"status[{sid}]" not in request.POST]
        if missing_students:
            messages.error(request, "Please mark attendance for every student.")
            return render(request, "teacher/mark_attendance.html", context=locals())

        # Save attendance
        for student_id in student_ids:
            status = request.POST.get(f"status[{student_id}]")
            StudentAttendance.objects.update_or_create(
                student_id=student_id,
                date=today,
                academic_year=academic_year,
                term=selected_term,
                defaults={"was_present": status=="present", "recorded_by": teacher, "class_id_id": class_id}
            )
        messages.success(request, "Attendance successfully submitted.")
        return redirect("teacher:student_attendance_summary")

    return render(request, "teacher/mark_attendance.html", {
        "assigned_classes": assigned_classes,
        "today": today,
        "academic_year": academic_year,
        "term": selected_term,
        "academic_years": valid_years,
        "terms": valid_terms,
    })



# Grade bucket for letters
GRADE_SCALE = [
    (90, "A"),
    (80, "B"),
    (70, "C"),
    (60, "D"),
    (0, "F")
]

def get_grade(mark):
    """Return letter grade based on numeric mark."""
    for threshold, grade in GRADE_SCALE:
        if mark >= threshold:
            return grade
    return "F"

def get_remark(mark):
    """Return remark based on your scoring bucket."""
    if mark >= 90:
        return "Distinction"
    elif mark >= 80:
        return "Excellent"
    elif mark >= 70:
        return "Very Good"
    elif mark >= 60:
        return "Good"
    elif mark >= 55:
        return "Credit"
    elif mark >= 50:
        return "Pass"
    elif mark >= 45:
        return "Weak Pass"
    elif mark >= 39:
        return "Unsatisfactory"
    else:
        return "Fail"


from django.template.loader import render_to_string

@login_required
def generate_student_report(request):
    teacher = request.user.teacher_profile

    # --- 1. Determine term and academic year ---
    selected_term, academic_year = get_smart_term()
    academic_year = request.GET.get("academic_year", academic_year).strip()
    selected_term = request.GET.get("term", str(selected_term)).strip()
    selected_class_id = request.GET.get("class_id", "all")
    student_id = request.GET.get("student")

    # --- 2. Get classes assigned to this teacher ---
    assigned_class_teachers = ClassTeacher.objects.filter(
        teacher=teacher
    ).select_related("assigned_class")
    assigned_classes = [ct.assigned_class for ct in assigned_class_teachers]

    if selected_class_id != "all":
        assigned_classes = [c for c in assigned_classes if str(c.id) == selected_class_id]
        if not assigned_classes:
            context = {"error": "You are not assigned to this class."}
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                html = render_to_string("teacher/partials/_report_card_partial.html", context, request=request)
                return JsonResponse({"html": html})
            return render(request, "teacher/generate_student_report.html", context)

    # --- 3. Initialize empty context for first load ---
    context = {
        "student": None,
        "term": {"number": selected_term, "academic_year": academic_year},
        "subjects": [],
        "summary": {},
        "comment": "",
        "assigned_classes": assigned_classes,
        "user": request.user,
        "now": datetime.datetime.now(),
        "term_details": {
            "enrollment": 0,
            "term_begin": "N/A",
            "vacation_date": "N/A",
            "next_term_begin": ""  # leave blank for handwriting
        }
    }

    # --- 4. If a student is selected, fetch results and attendance ---
    if student_id:
        student_history = StudentClassHistory.objects.filter(
            student_id=student_id,
            class_group__in=assigned_classes,
            academic_year=academic_year
        ).first()

        if student_history:
            student = student_history.student
            student_class = student_history.class_group

            # --- Fetch student results ---
            results = Result.objects.filter(
                student=student,
                term=selected_term,
                academic_year=academic_year
            ).select_related('subject')

            subjects_data = []
            total_marks = 0
            max_total_per_subject = 100

            for r in results:
                total = float(r.final_mark or 0)
                total_marks += total
                subjects_data.append({
                    "subject": r.subject.name if r.subject else "N/A",
                    "class_score": float(r.ca_50 or 0),
                    "exam_score": float(r.exam_50 or 0),
                    "total": total,
                    "rank": r.position or "N/A",
                    "remark": get_remark(total),
                    "grade": get_grade(total)
                })

            # --- Attendance calculation ---
            total_days = StudentAttendance.objects.filter(
                student=student,
                academic_year=academic_year,
                term=selected_term
            ).count()
            present_days = StudentAttendance.objects.filter(
                student=student,
                academic_year=academic_year,
                term=selected_term,
                was_present=True
            ).count()
            attendance_percentage = round((present_days / total_days) * 100, 2) if total_days else 0

            # --- Summary calculation ---
            subject_count = len(subjects_data)
            percentage = round((total_marks / (subject_count * max_total_per_subject)) * 100, 2) if subject_count else 0
            grade_average = get_grade(percentage)

            # --- Class rank ---
            student_totals = Result.objects.filter(
                class_group=student_class,
                term=selected_term,
                academic_year=academic_year
            ).values('student_id').annotate(
                total_marks=Sum(F('final_mark'), output_field=FloatField())
            ).order_by('-total_marks')

            rank = next(
                (i + 1 for i, s in enumerate(student_totals) if s['student_id'] == student.id),
                "N/A"
            )

            # --- Term details ---
            term_config = TermConfig.objects.filter(
                term=selected_term,
                academic_year=academic_year
            ).first()
            term_begin = term_config.start_date.strftime("%d/%m/%Y") if term_config else "N/A"
            vacation_date = term_config.end_date.strftime("%d/%m/%Y") if term_config else "N/A"

            # --- Enrollment (students in this class/year) ---
            enrollment = StudentClassHistory.objects.filter(
                class_group=student_class,
                academic_year=academic_year
            ).count()

            # --- Update context ---
            context.update({
                "student": {
                    "name": f"{student.last_name} {student.first_name} {student.middle_name or ''}".strip(),
                    "class": student_class.name,
                    "roll_number": student.admission_number,
                    "dob": student.date_of_birth.strftime("%B %d, %Y") if student.date_of_birth else "N/A",
                    "attendance": attendance_percentage,
                    "class_teacher": getattr(student_class, 'class_teacher', teacher).__str__()
                },
                "subjects": subjects_data,
                "comment": "",  # leave blank for handwriting
                "summary": {
                    "total_marks": round(total_marks, 2),
                    "percentage": percentage,
                    "grade_average": grade_average,
                    "class_rank": f"{rank} out of {len(student_totals)}" if rank != "N/A" else "N/A"
                },
                "term_details": {
                    "enrollment": enrollment,
                    "term_begin": term_begin,
                    "vacation_date": vacation_date,
                    "next_term_begin": ""  # leave blank
                }
            })

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        html = render_to_string("teacher/partials/_report_card_partial.html", context, request=request)
        return JsonResponse({"html": html})

    return render(request, "teacher/generate_student_report.html", context)
