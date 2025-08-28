from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import render, redirect
from django.contrib.auth import get_user_model
from django.http import JsonResponse, HttpResponseForbidden
from core.models import (
    ResultUploadDeadline, School, StudentMark, Result, SubjectTeacher, 
    ClassTeacher, TeacherAttendance, Teacher, ClassGroup, TermConfig
)
from django.contrib import messages
from datetime import timedelta, date
from django.utils import timezone
from django.utils.timezone import localdate
from pytz import timezone as pytz_timezone
import json
from django.db.models import Q
from decimal import Decimal
from django.db.models import Avg
from django.urls import reverse_lazy
from collections import defaultdict
from statistics import mean
from pytz import timezone as pytz_timezone


User = get_user_model()

#------------ HELPERS -----------------
@login_required
def get_available_terms(request):
    """Returns available academic terms and years with smart default for current date."""
    today = localdate()

    # Generate academic years and terms
    academic_years = [{"id": year, "name": f"{year}/{year+1}"} for year in range(2020, 2050)]
    terms = [{"id": i+1, "name": term} for i, term in enumerate(["Term 1", "Term 2", "Term 3"])]

    # Determine base academic year from GET param or default to current year
    academic_year_str = request.GET.get("academic_year", "")
    try:
        base_year = int(academic_year_str.split("/")[0])
    except (ValueError, IndexError):
        base_year = today.year
    academic_year_str = f"{base_year}/{base_year + 1}"

    # Check if today falls within a term
    current_term_config = TermConfig.objects.filter(
        start_date__lte=today, end_date__gte=today
    ).order_by("start_date").first()

    if current_term_config:
        selected_term_name = current_term_config.term
        selected_academic_year = current_term_config.academic_year
    else:
        # Fallback to last past term
        last_term = TermConfig.objects.filter(end_date__lt=today).order_by("-end_date").first()
        if last_term:
            selected_term_name = last_term.term
            selected_academic_year = last_term.academic_year
        else:
            # No past term exists, fallback to first term of requested/default year
            selected_term_name = "Term 1"
            selected_academic_year = academic_year_str

    return JsonResponse({
        "academic_years": [ay["name"] for ay in academic_years],
        "terms": [t["name"] for t in terms],
        "selected_academic_year": selected_academic_year,
        "selected_term": selected_term_name
    })


def get_filtered_student_marks(request, base_queryset, subjects=None, classes=None):
    """
    Returns filtered StudentMark queryset along with selected year and term.
    
    Args:
        request: Django request object
        base_queryset: initial StudentMark queryset to filter
        subjects: list/queryset of Subject instances (optional)
        classes: list/queryset of ClassGroup instances (optional)
    
    Returns:
        (filtered_queryset, selected_year, selected_term, all_years, all_terms)
    """
    # Filter by subjects and classes if provided
    if subjects is not None:
        base_queryset = base_queryset.filter(subject__in=subjects)
    if classes is not None:
        base_queryset = base_queryset.filter(class_group__in=classes)

    # Get term/year options and defaults
    filter_options = json.loads(get_available_terms(request).content)
    all_years = filter_options["academic_years"]
    all_terms = filter_options["terms"]

    # Determine selected year and term
    year_param = request.GET.get("academic_year")
    term_param = request.GET.get("term")

    selected_year = year_param if year_param in all_years else filter_options["selected_academic_year"]
    selected_term = term_param if term_param in all_terms else filter_options["selected_term"]

    # Filter queryset by selected year and term
    if selected_year:
        base_queryset = base_queryset.filter(academic_year=selected_year)
    if selected_term:
        base_queryset = base_queryset.filter(term=selected_term)

    return base_queryset, selected_year, selected_term, all_years, all_terms

#------------ ADMIN DASHBOARD -----------------------

@login_required
def admin_dashboard(request):
    return render(request, 'admin_dashboard.html')

def cis_registration(request):
    # Ensure the user is an authenticated admin to access this page
    if not request.user.is_authenticated or request.user.role != 'admin':
        return HttpResponseForbidden("You don't have permission to access this page.")
    
    admin_user = request.user
    district = admin_user.district

    if request.method == "POST":
        # Extract form data
        staff_id = request.POST.get('staff_id')
        license_number = request.POST.get('license_number')
        middle_name = request.POST.get('middle_name')
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        phone_number = request.POST.get('phone_number', '') 
        sex = request.POST.get('sex')  # ✅ New
        password1 = request.POST.get('password1')
        password2 = request.POST.get('password2')

        # Validate passwords
        if password1 != password2:
            messages.error(request, "Passwords do not match.")
            return redirect('dashboards:cis_registration')

        # Ensure only one CIS per district
        if User.objects.filter(role='cis', district=district).exists():
            messages.error(request, "A CIS user is already assigned to this district.")
            return redirect('dashboards:cis_registration')
        
        # Create new CIS user
        user = User.objects.create_user(
            staff_id=staff_id,
            license_number=license_number,
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            email=email,
            phone_number=phone_number,
            sex=sex,  # ✅ Store value
            password=password1,  
            role='cis',  
            district=district,  
        )
        
        district.cis = user
        district.save()

        messages.success(request, "CIS user registered successfully.")
        return redirect('dashboards:cis_registration')  

    # GET request - render registration form
    return render(request, 'dashboards/cis_registration.html', {'district': district})


#------------ CIS DASHBOARD -----------------------

@login_required
def cis_dashboard(request):
    # Ensure the user is a CIS (Circuit Information System) user and is assigned to a district
    user = request.user
    if user.role != "cis" or not user.district:
        return redirect("homepage")

    # Get the district and associated schools
    district = user.district
    schools_in_district = School.objects.filter(district=district)

    # Load filter options for academic years and terms from the shared helper
    filter_options = json.loads(get_available_terms(request).content)
    available_years = [year["name"] for year in filter_options.get("academic_years", [])]
    available_terms = [term["name"] for term in filter_options.get("terms", [])]

    # Get selected academic year and term from the request
    academic_year = request.GET.get("academic_year", "").strip()
    term = request.GET.get("term", "").strip()

    # Validate and select the academic year and term
    selected_year = academic_year if academic_year in available_years else filter_options.get("selected_academic_year")
    selected_term = term if term in available_terms else filter_options.get("selected_term", "Term 1")

    # If no valid academic year or term, show an error message
    if not selected_year or not selected_term:
        return render(request, "dashboards/cis_dashboard.html", {
            "error": "No academic data available.",
            "academic_years": available_years,
            "terms": available_terms,
        })

    # Get relevant marks for students in the selected district, academic year, and term
    marks_qs = StudentMark.objects.filter(
        student__school__in=schools_in_district,
        academic_year=selected_year,
        term=selected_term,
        subject__results__status="Submitted"
    ).select_related("student__school", "subject")

    # De-duplicate marks by student-subject pair to avoid over-counting
    seen = set()
    cleaned_marks = []
    for m in marks_qs:
        key = (m.student.id, m.subject.id)
        if key not in seen:
            seen.add(key)
            cleaned_marks.append({
                "student_id": m.student.id,
                "school_name": m.student.school.name,
                "subject_name": m.subject.name,
                "mark": m.mark
            })

    # === Stats ===
    total_schools = schools_in_district.count()  # Total number of schools in the district
    total_teachers = sum(
        school.staff_members.filter(role__in=["teacher", "headteacher"]).count()
        for school in schools_in_district
    )  # Total number of teachers in the district
    total_students_assessed = len(set(entry["student_id"] for entry in cleaned_marks))  
    total_district_average = round(mean([entry["mark"] for entry in cleaned_marks]), 2) if cleaned_marks else 0  

    # === Grouped Averages ===
    school_marks = defaultdict(list)
    subject_marks = defaultdict(list)

    for entry in cleaned_marks:
        school_marks[entry["school_name"]].append(entry["mark"])  # Group marks by school
        subject_marks[entry["subject_name"]].append(entry["mark"])  # Group marks by subject

    # Best and worst performing schools based on average score
    best_performing_schools = sorted([
        {"school": school, "average_score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ], key=lambda x: x["average_score"], reverse=True)[:5]

    weakest_performing_schools = sorted([
        {"school": school, "average_score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ], key=lambda x: x["average_score"])[:5]

    # Best and worst performing subjects based on average score
    best_performing_subjects = sorted([
        {"subject": subject, "average_score": round(mean(marks), 2)}
        for subject, marks in subject_marks.items()
    ], key=lambda x: x["average_score"], reverse=True)[:5]

    weakest_performing_subjects = sorted([
        {"subject": subject, "average_score": round(mean(marks), 2)}
        for subject, marks in subject_marks.items()
    ], key=lambda x: x["average_score"])[:5]

    # Performance trend data across schools
    trend_data = [
        {"school": school, "score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ]

    # Fetch headteacher results submissions for the selected academic year and term
    headteacher_results = Result.objects.filter(
        school__in=schools_in_district,
        academic_year=selected_year,
        term=selected_term,
        status="Submitted"
    )

    # Prepare formatted notifications for result submissions
    notifications = headteacher_results.values(
        "school__name", "school__headteacher__first_name", "school__headteacher__last_name",
        "term", "academic_year", "class_group__name", "subject__name"
    ).distinct().order_by("-academic_year", "-term")[:10]

    formatted_notifications = [
        f"{entry['school__headteacher__first_name']} {entry['school__headteacher__last_name']} submitted {entry['class_group__name']} {entry['subject__name']} results for {entry['school__name']} ({entry['term']} {entry['academic_year']})"
        for entry in notifications
        if entry["school__headteacher__first_name"] and entry["school__headteacher__last_name"]
    ]

    # Handle AJAX requests and return data as JSON
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "total_schools": total_schools,
            "total_teachers": total_teachers,
            "total_students_assessed": total_students_assessed,
            "total_district_average": total_district_average,
            "best_performing_schools": best_performing_schools,
            "weakest_performing_schools": weakest_performing_schools,
            "best_performing_subjects": best_performing_subjects,
            "weakest_performing_subjects": weakest_performing_subjects,
            "performance_trends": trend_data,
            "notifications": formatted_notifications,
        })

    # Return the rendered dashboard template with data
    return render(request, "dashboards/cis_dashboard.html", {
        "academic_years": available_years,
        "terms": available_terms,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "total_schools": total_schools,
        "total_teachers": total_teachers,
        "total_students_assessed": total_students_assessed,
        "total_district_average": total_district_average,
        "best_performing_schools": best_performing_schools,
        "weakest_performing_schools": weakest_performing_schools,
        "best_performing_subjects": best_performing_subjects,
        "weakest_performing_subjects": weakest_performing_subjects,
        "performance_trends": trend_data,
        "notifications": formatted_notifications,
    })


#------------------------- SISO DASHBOARD -----------------------
@login_required
def siso_dashboard(request):
    # Ensure the user is a SISO and has a circuit assigned
    user = request.user
    if user.role != "siso" or not user.circuit:
        return redirect("homepage")

    # Get the circuit and associated schools
    circuit = user.circuit
    schools_in_circuit = School.objects.filter(circuit=circuit)

    # Load filter options for academic years and terms from the shared helper
    filter_options = json.loads(get_available_terms(request).content)
    available_years = [year["name"] for year in filter_options.get("academic_years", [])]
    available_terms = [term["name"] for term in filter_options.get("terms", [])]

    # Get selected academic year and term from the request
    academic_year = request.GET.get("academic_year", "").strip()
    term = request.GET.get("term", "").strip()

    # Validate and select the academic year and term
    selected_year = academic_year if academic_year in available_years else filter_options.get("selected_academic_year")
    selected_term = term if term in available_terms else filter_options.get("selected_term", "Term 1")

    # If no valid academic year or term, show an error message
    if not selected_year or not selected_term:
        return render(request, "dashboards/siso_dashboard.html", {
            "error": "No academic data available.",
            "academic_years": available_years,
            "terms": available_terms,
        })

    # Get relevant marks for students in the selected circuit, academic year, and term
    marks_qs = StudentMark.objects.filter(
        student__school__in=schools_in_circuit,
        academic_year=selected_year,
        term=selected_term,
        subject__results__status="Submitted"
    ).select_related("student__school", "subject")

    # De-duplicate marks by student-subject pair
    seen = set()
    cleaned_marks = []
    for m in marks_qs:
        key = (m.student.id, m.subject.id)
        if key not in seen:
            seen.add(key)
            cleaned_marks.append({
                "student_id": m.student.id,
                "school_name": m.student.school.name,
                "subject_name": m.subject.name,
                "mark": m.mark
            })

    # Dashboard stats
    total_schools = schools_in_circuit.count()
    total_teachers = sum(
        school.staff_members.filter(role__in=["teacher", "headteacher"]).count()
        for school in schools_in_circuit
    )
    total_students_assessed = len(set(entry["student_id"] for entry in cleaned_marks))
    total_circuit_average = round(mean([entry["mark"] for entry in cleaned_marks]), 2) if cleaned_marks else 0

    # Group marks by school and subject
    school_marks = defaultdict(list)
    subject_marks = defaultdict(list)

    for entry in cleaned_marks:
        school_marks[entry["school_name"]].append(entry["mark"])
        subject_marks[entry["subject_name"]].append(entry["mark"])

    # Get best and worst performing schools
    best_performing_schools = sorted([
        {"school": school, "average_score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ], key=lambda x: x["average_score"], reverse=True)[:5]

    weakest_performing_schools = sorted([
        {"school": school, "average_score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ], key=lambda x: x["average_score"])[:5]

    # Get best and worst performing subjects
    best_performing_subjects = sorted([
        {"subject": subject, "average_score": round(mean(marks), 2)}
        for subject, marks in subject_marks.items()
    ], key=lambda x: x["average_score"], reverse=True)[:5]

    weakest_performing_subjects = sorted([
        {"subject": subject, "average_score": round(mean(marks), 2)}
        for subject, marks in subject_marks.items()
    ], key=lambda x: x["average_score"])[:5]

    # Performance trend data across schools
    trend_data = [
        {"school": school, "score": round(mean(marks), 2)}
        for school, marks in school_marks.items()
    ]

    # Result submission notifications from headteachers
    headteacher_results = Result.objects.filter(
        school__in=schools_in_circuit,
        academic_year=selected_year,
        term=selected_term,
        status="Submitted"
    )

    # Prepare formatted notifications for result submissions
    notifications = headteacher_results.values(
        "school__name", "school__headteacher__first_name", "school__headteacher__last_name",
        "term", "academic_year", "class_group__name", "subject__name"
    ).distinct().order_by("-academic_year", "-term")[:10]

    formatted_notifications = [
        f"{entry['school__headteacher__first_name']} {entry['school__headteacher__last_name']} submitted {entry['class_group__name']} {entry['subject__name']} results for {entry['school__name']} ({entry['term']} {entry['academic_year']})"
        for entry in notifications
        if entry["school__headteacher__first_name"] and entry["school__headteacher__last_name"]
    ]

    # Get the result upload deadline for the district
    deadline_obj = ResultUploadDeadline.objects.filter(district=circuit.district).first()

    # Prepare deadline status based on remaining time
    if deadline_obj:
        deadline_date = deadline_obj.deadline_date
        time_remaining = deadline_date - timezone.now().date()

        notification_color = "danger" if time_remaining <= timedelta(days=14) else "info"

        deadline_status = {
            "status": notification_color,
            "message": f"Result upload deadline is {time_remaining.days} days away.",
            "deadline_date": deadline_date,
        }
    else:
        deadline_status = None
        time_remaining = None

    # Handle AJAX requests and return data as JSON
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "total_schools": total_schools,
            "total_teachers": total_teachers,
            "total_students_assessed": total_students_assessed,
            "total_circuit_average": total_circuit_average,
            "best_performing_schools": best_performing_schools,
            "weakest_performing_schools": weakest_performing_schools,
            "best_performing_subjects": best_performing_subjects,
            "weakest_performing_subjects": weakest_performing_subjects,
            "performance_trends": trend_data,
            "notifications": formatted_notifications,
            "deadline_status": deadline_status,
            "time_remaining": time_remaining.days if time_remaining else None,
        })

    # Return the rendered dashboard template with data
    return render(request, "dashboards/siso_dashboard.html", {
        "academic_years": available_years,
        "terms": available_terms,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "total_schools": total_schools,
        "total_teachers": total_teachers,
        "total_students_assessed": total_students_assessed,
        "total_circuit_average": total_circuit_average,
        "best_performing_schools": best_performing_schools,
        "weakest_performing_schools": weakest_performing_schools,
        "best_performing_subjects": best_performing_subjects,
        "weakest_performing_subjects": weakest_performing_subjects,
        "performance_trends": trend_data,
        "notifications": formatted_notifications,
        "deadline_status": deadline_status,
    })

#--------------- HEADTEACHER DASHBOARD ----------------
@login_required
def headteacher_dashboard(request):
    user = request.user
    if not hasattr(user, 'school'):
        return redirect("homepage")
    school = user.school

    student_marks, selected_year, selected_term, all_years, all_terms = get_filtered_student_marks(
        request,
        StudentMark.objects.filter(student__school=school)
    )

    if not selected_year or not selected_term:
        error_msg = "No academic data available."
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"error": error_msg})
        return render(request, "dashboards/headteacher_dashboard.html", {"error": error_msg, "academic_years": all_years, "terms": all_terms})

    # Metrics
    total_students_assessed = student_marks.values("student").distinct().count()
    total_school_average = student_marks.aggregate(avg=Avg("mark"))["avg"] or 0
    total_teachers = school.teachers.count()

    best_subjects = list(student_marks.values("subject__name").annotate(avg_mark=Avg("mark")).order_by("-avg_mark")[:2])
    weakest_subjects = list(student_marks.values("subject__name").annotate(avg_mark=Avg("mark")).order_by("avg_mark")[:2])
    best_classes = list(student_marks.values("class_group__name").annotate(avg_mark=Avg("mark")).order_by("-avg_mark")[:3])
    trend_data = [{"class_name": t["class_group__name"], "score": float(t["avg_mark"])} for t in student_marks.values("class_group__name").annotate(avg_mark=Avg("mark")).order_by("class_group__name")]

    # Recent uploads
    uploads = Result.objects.filter(school=school, academic_year=selected_year, term=selected_term)\
        .values("teacher__first_name","teacher__last_name","subject__name","class_group__name","term","academic_year")\
        .distinct().order_by("-academic_year","-term")[:10]
    notifications = [f"{u['teacher__first_name']} {u['teacher__last_name']} uploaded {u['subject__name']} for {u['class_group__name']} ({u['term']} {u['academic_year']})" for u in uploads if u["teacher__first_name"] and u["teacher__last_name"]]

    # Deadline
    deadline_obj = ResultUploadDeadline.objects.filter(district=school.district).first()
    if deadline_obj:
        deadline_date = deadline_obj.deadline_date
        time_remaining = deadline_date - timezone.now().date()
        notification_color = "danger" if time_remaining <= timedelta(days=14) else "info"
        deadline_status = {"status": notification_color, "message": f"Result upload deadline is {time_remaining.days} days away.", "deadline_date": deadline_date}
    else:
        deadline_status = None
        time_remaining = None

    # Attendance
    today = localdate()
    teachers = Teacher.objects.filter(school=school, user__role__in=["teacher","headteacher"])
    attendance_qs = TeacherAttendance.objects.select_related("teacher__user").filter(
        teacher__in=teachers,
        academic_year=selected_year,
        term=selected_term,
        date=today
    )
    formatted_attendance = [{
        "teacher__user__first_name": r.teacher.user.first_name,
        "teacher__user__last_name": r.teacher.user.last_name,
        "check_in_time": r.check_in_time,
        "check_out_time": r.check_out_time,
        "was_present": r.was_present,
        "is_late": r.is_late,
        "id": r.id,
        "confirmed_by_headteacher": bool(r.confirmed_by_headteacher),
        "confirmation_time": r.confirmation_time,
    } for r in attendance_qs]

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "total_students_assessed": total_students_assessed,
            "total_school_average": round(total_school_average,2),
            "total_teachers": total_teachers,
            "best_performing_subjects":[{"subject":s["subject__name"],"average_score":float(s["avg_mark"])} for s in best_subjects],
            "worst_performing_subjects":[{"subject":s["subject__name"],"average_score":float(s["avg_mark"])} for s in weakest_subjects],
            "best_performing_classes":[{"class_name":c["class_group__name"],"average_score":float(c["avg_mark"])} for c in best_classes],
            "performance_trends": trend_data,
            "notifications": notifications,
            "deadline_status": deadline_status,
            "time_remaining": time_remaining.days if deadline_obj else None,
            "attendance_summary": formatted_attendance
        })

    return render(request, "dashboards/headteacher_dashboard.html", {
        "academic_years": all_years,
        "terms": all_terms,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "total_students_assessed": total_students_assessed,
        "total_school_average": round(total_school_average,2),
        "total_teachers": total_teachers,
        "best_performing_subjects": best_subjects,
        "weakest_performing_subjects": weakest_subjects,
        "best_performing_classes": best_classes,
        "performance_trends": trend_data,
        "notifications": notifications,
        "deadline_status": deadline_status,
        "attendance_summary": formatted_attendance
    })

#------------ TEACHER DASHBOARDS -----------------------

@login_required
def class_teacher_dashboard(request):
    user = request.user
    teacher = getattr(user, 'teacher_profile', None)
    if not teacher:
        return redirect('homepage')

    # Assigned classes
    assigned_classes = ClassGroup.objects.filter(
        id__in=ClassTeacher.objects.filter(teacher=teacher).values_list('assigned_class', flat=True)
    )
    if not assigned_classes.exists():
        return redirect('homepage')

    # Selected class
    class_id = request.GET.get("class_id")
    assigned_class = assigned_classes.filter(id=class_id).first() if class_id and class_id.isdigit() else assigned_classes.first()
    if not assigned_class:
        return redirect('homepage')

    # Get filtered student marks and term/year info
    student_marks, selected_year, selected_term, all_years, all_terms = get_filtered_student_marks(
        request,
        StudentMark.objects.filter(class_group=assigned_class)
    )

    # === Analytics ===
    average_class_performance = student_marks.aggregate(avg_mark=Avg("mark"))["avg_mark"] or 0
    best_students = student_marks.values("student__last_name", "student__first_name").annotate(avg_mark=Avg("mark")).order_by("-avg_mark")[:3]
    weakest_students = student_marks.values("student__last_name", "student__first_name").annotate(avg_mark=Avg("mark")).order_by("avg_mark")[:3]
    top_subjects = student_marks.values("subject__name").annotate(avg_mark=Avg("mark")).order_by("-avg_mark")[:3]
    lowest_subjects = student_marks.values("subject__name").annotate(avg_mark=Avg("mark")).order_by("avg_mark")[:3]
    performance_trends = [
        {"subject": t["subject__name"], "avg_mark": float(t["avg_mark"])} 
        for t in student_marks.values("subject__name").annotate(avg_mark=Avg("mark")).order_by("subject__name")
    ]

    # === Deadline ===
    deadline_obj = ResultUploadDeadline.objects.filter(district=teacher.school.district).first()
    if deadline_obj:
        deadline_date = deadline_obj.deadline_date
        time_remaining = deadline_date - timezone.now().date()
        notification_color = "danger" if time_remaining <= timedelta(days=14) else "info"
        deadline_status = {"status": notification_color, "message": f"Result upload deadline is {time_remaining.days} days away.", "deadline_date": deadline_date}
    else:
        deadline_status = None
        time_remaining = None

    # === AJAX response ===
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "total_students_assessed": student_marks.values("student").distinct().count(),
            "average_class_performance": round(average_class_performance, 2),
            "best_students": [{"name": f"{s['student__last_name']} {s['student__first_name']}", "mark": round(s["avg_mark"], 2)} for s in best_students],
            "weakest_students": [{"name": f"{s['student__last_name']} {s['student__first_name']}", "mark": round(s["avg_mark"], 2)} for s in weakest_students],
            "top_performing_subject": {"subject__name": top_subjects[0]["subject__name"], "avg_mark": round(top_subjects[0]["avg_mark"], 2)} if top_subjects else None,
            "bottom_performing_subject": {"subject__name": lowest_subjects[0]["subject__name"], "avg_mark": round(lowest_subjects[0]["avg_mark"], 2)} if lowest_subjects else None,
            "performance_trends": performance_trends,
            "deadline_status": deadline_status,
            "time_remaining": time_remaining.days if deadline_obj else None
        })

    return render(request, "dashboards/class_teacher_dashboard.html", {
        "assigned_class": assigned_class,
        "available_classes": assigned_classes,
        "academic_years": all_years,
        "terms": all_terms,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "selected_class_id": assigned_class.id,
        "deadline_status": deadline_status,
    })


@login_required
def subject_teacher_dashboard(request):
    user = request.user
    teacher = getattr(user, 'teacher_profile', None)
    if not teacher:
        return redirect('homepage')

    # Assigned subjects and classes
    subject_teachers = SubjectTeacher.objects.filter(teacher=teacher)
    assigned_subjects = [st.subject for st in subject_teachers]
    assigned_classes = set(c for st in subject_teachers for c in st.assigned_classes.all())

    # Optional filters
    subject_id = request.GET.get("subject_id")
    class_id = request.GET.get("class_id")

    student_marks, selected_year, selected_term, all_years, all_terms = get_filtered_student_marks(
        request,
        StudentMark.objects.all(),
        subjects=assigned_subjects,
        classes=assigned_classes
    )

    if subject_id:
        student_marks = student_marks.filter(subject_id=subject_id)
    if class_id:
        student_marks = student_marks.filter(class_group_id=class_id)

    # Metrics
    total_students_assessed = student_marks.values("student_id").distinct().count()
    average_class_performance = round(student_marks.aggregate(avg_mark=Avg("mark"))["avg_mark"] or 0, 2)

    best_students = student_marks.values("student__last_name", "student__first_name").annotate(avg_mark=Avg("mark")).order_by("-avg_mark")[:3]
    weakest_students = student_marks.values("student__last_name", "student__first_name").annotate(avg_mark=Avg("mark")).order_by("avg_mark")[:3]

    # Score buckets
    score_buckets = {k: 0 for k in ["90-100","80-89","70-79","60-69","55-59","50-54","45-49","40-44","0-39"]}
    for student in student_marks.values("student_id").annotate(avg_mark=Avg("mark")):
        avg = student["avg_mark"]
        if avg >= 90: score_buckets["90-100"] += 1
        elif avg >= 80: score_buckets["80-89"] += 1
        elif avg >= 70: score_buckets["70-79"] += 1
        elif avg >= 60: score_buckets["60-69"] += 1
        elif avg >= 55: score_buckets["55-59"] += 1
        elif avg >= 50: score_buckets["50-54"] += 1
        elif avg >= 45: score_buckets["45-49"] += 1
        elif avg >= 40: score_buckets["40-44"] += 1
        else: score_buckets["0-39"] += 1

    # Deadline
    deadline_obj = ResultUploadDeadline.objects.filter(district=teacher.school.district).first()
    if deadline_obj:
        deadline_date = deadline_obj.deadline_date
        time_remaining = deadline_date - timezone.now().date()
        notification_color = "danger" if time_remaining <= timedelta(days=14) else "info"
        deadline_status = {"status": notification_color, "message": f"Result upload deadline is {time_remaining.days} days away.", "deadline_date": deadline_date}
    else:
        deadline_status = None
        time_remaining = None

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "total_students_assessed": total_students_assessed,
            "average_class_performance": average_class_performance,
            "best_students": [{"name": f"{s['student__first_name']} {s['student__last_name']}", "mark": round(s["avg_mark"], 2)} for s in best_students],
            "weakest_students": [{"name": f"{s['student__first_name']} {s['student__last_name']}", "mark": round(s["avg_mark"], 2)} for s in weakest_students],
            **{f"bucket_{k.replace('-', '_')}": v for k,v in score_buckets.items()},
            "score_buckets": score_buckets,
            "deadline_status": deadline_status,
            "time_remaining": time_remaining.days if deadline_obj else None
        })

    return render(request, "dashboards/subject_teacher_dashboard.html", {
        "assigned_subjects": assigned_subjects,
        "assigned_classes": assigned_classes,
        "selected_subject": subject_id,
        "selected_class": class_id,
        "terms": all_terms,
        "academic_years": all_years,
        "selected_year": selected_year,
        "selected_term": selected_term,
        "deadline_status": deadline_status,
    })



@login_required
def teacher_dashboard(request):
    return render(request, 'dashboards/teacher_dashboard.html')

