# --- Standard Library ---
import os
import io
import csv
import json
import logging
from collections import defaultdict
from datetime import time, datetime, timedelta

# --- Django Core ---
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.db.models import Count, F, Q, Max, Avg
from django.utils import timezone
from django.utils.timezone import now, localdate, localtime
from django.utils.text import slugify
from django.core.files.storage import default_storage
from django.core.validators import validate_email, RegexValidator
from django.core.exceptions import ValidationError
from django.contrib.auth.hashers import make_password
from django.core.paginator import Paginator
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.db import IntegrityError

# --- Third-party Libraries ---
import pandas as pd
import matplotlib
matplotlib.use("Agg")  # set backend before pyplot
import matplotlib.pyplot as plt
from matplotlib.backends.backend_agg import FigureCanvasAgg as FigureCanvas

from openpyxl import Workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, Image
)

# --- Internal Imports ---
from core.models import (
    Department, Subject, Result, Teacher, ClassTeacher, SubjectTeacher,
    ClassGroup, StudentMark, Notification, TeacherAttendance, StudentAttendance,
    Student, TermConfig, Holiday, Event
)

# --- Logging ---
logger = logging.getLogger(__name__)

# --- User Model ---
User = get_user_model()



@csrf_exempt
def save_last_page(request):
    """Save the last visited page in Django session."""
    if request.method == "POST":
        data = json.loads(request.body)
        request.session["last_page"] = data.get("last_page")
        return JsonResponse({"status": "success"})
    return JsonResponse({"error": "Invalid request"}, status=400)

def get_last_page(request):
    """Retrieve the last visited page from session."""
    last_page = request.session.get("last_page", None)
    return JsonResponse({"last_page": last_page})

#---------------- SUBJECT MANAGEMENT -----------------------

def subject_management(request):
    return render(request, 'school/subject_management.html')

def add_subject_to_department(request):
    if request.method == "POST":
        department_id = request.POST.get('department')
        subject_name = request.POST.get('subject_name')

        if not department_id or not subject_name:
            return JsonResponse({"error": "Department and subject name are required"}, status=400)

        department = Department.objects.get(id=department_id)
        
        # First, create the subject without assigning department
        subject = Subject.objects.create(name=subject_name)

        # Then, use `.set()` to assign the department
        subject.department.set([department])  # ✅ Correct way for ManyToManyField

        return JsonResponse({"message": "Subject added successfully"})

    return JsonResponse({"error": "Invalid request"}, status=400)



@login_required
def assign_teacher_to_subject(request, teacher_id, subject_id):
    user_school = request.user.school
    teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)

    # ✅ Safely fetch subject without using .get() on a M2M join
    subject = get_object_or_404(Subject, id=subject_id)

    # ✅ Ensure subject is linked to at least one department in this school
    if not Department.objects.filter(subjects=subject, schools=user_school).exists():
        return JsonResponse({"error": "Subject is not linked to your school via department"}, status=400)

    # ✅ Prevent assignment if teacher is already a class teacher
    if ClassTeacher.objects.filter(teacher=teacher).exists():
        return JsonResponse({"error": "Teacher is already assigned as a class teacher and cannot be a subject teacher."}, status=400)

    if request.method == 'POST':
        assigned_class_ids = request.POST.getlist('assigned_class_ids')

        # ✅ Filter assigned classes within the teacher's school
        assigned_classes = ClassGroup.objects.filter(id__in=assigned_class_ids, school=user_school)
        if not assigned_classes.exists():
            return JsonResponse({"error": "Invalid class selection."}, status=400)

        # ✅ Assign the subject to the teacher's M2M assigned_subjects
        teacher.assigned_subjects.add(subject)

        # ✅ Create or update SubjectTeacher record
        subject_teacher, created = SubjectTeacher.objects.get_or_create(
            teacher=teacher,
            subject=subject,
            defaults={'managed_by': request.user if request.user.role == 'headteacher' else None}
        )
        subject_teacher.assigned_classes.set(assigned_classes)

        # ✅ Set managed_by if not already set and user is headteacher
        if subject_teacher.managed_by is None and request.user.role == 'headteacher':
            subject_teacher.managed_by = request.user

        subject_teacher.save()

        return JsonResponse({"message": "Subject and classes assigned successfully!"})

    return JsonResponse({"error": "Invalid request method"}, status=400)



@login_required
def remove_teacher_from_subject(request, teacher_id, subject_id):
    user_school = request.user.school
    if not user_school:
        return JsonResponse({"error": "User is not associated with any school"}, status=400)

    teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)
    subject = get_object_or_404(Subject, id=subject_id)

    if request.method == 'POST':
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON data"}, status=400)

        assigned_class_ids = data.get("assigned_class_ids", [])

        subject_teacher = SubjectTeacher.objects.filter(teacher=teacher, subject=subject).first()

        if not subject_teacher:
            return JsonResponse({"error": "Teacher is not assigned to this subject"}, status=400)

        if assigned_class_ids:
            subject_teacher.assigned_classes.remove(
                *ClassGroup.objects.filter(id__in=assigned_class_ids, school=user_school)
            )

        if subject_teacher.assigned_classes.count() == 0:
            subject_teacher.delete()
            teacher.assigned_subjects.remove(subject)

        teacher.save()

        return JsonResponse({"message": "Teacher removed from subject successfully!"})

    return JsonResponse({"error": "Invalid request method"}, status=400)


#----------------------- API ENDPOINTS -----------------------------------
@login_required
def get_classes_by_teacher_and_subject(request):
    teacher_id = request.GET.get("teacher_id")
    subject_id = request.GET.get("subject_id")

    if not teacher_id or not subject_id:
        return JsonResponse({"error": "Both teacher and subject are required"}, status=400)

    try:
        subject_teacher = SubjectTeacher.objects.get(teacher_id=teacher_id, subject_id=subject_id)
        class_groups = subject_teacher.assigned_classes.all()
        classes = [{"id": cls.id, "name": cls.name} for cls in class_groups]
        return JsonResponse({"classes": classes})
    except SubjectTeacher.DoesNotExist:
        return JsonResponse({"classes": []})


@login_required
def get_subjects_by_teacher(request, teacher_id):  # <-- changed
    user_school = request.user.school

    if not teacher_id or not user_school:
        return JsonResponse({"error": "Invalid request"}, status=400)

    teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)
    subjects = teacher.assigned_subjects.all()

    return JsonResponse([{"id": s.id, "name": s.name} for s in subjects], safe=False)  # <-- changed to list directly


@login_required
def get_subjects_by_department(request):
    """Fetch subjects based on the selected department, ensuring it belongs to the user's school."""
    department_id = request.GET.get("department_id")
    user_school = request.user.school

    if not department_id:
        return JsonResponse({"error": "Department ID is required"}, status=400)

    try:
        # ✅ Confirm the department is linked to the user's school
        department = Department.objects.get(id=department_id, schools=user_school)

        # ✅ Fetch subjects linked to that department
        subjects = Subject.objects.filter(department=department).values("id", "name")

        return JsonResponse({"subjects": list(subjects)})

    except Department.DoesNotExist:
        return JsonResponse({"error": "Invalid department selection"}, status=400)


@login_required
def get_departments(request):
    """Fetch departments belonging to the logged-in user's school."""
    if not hasattr(request.user, "school") or request.user.school is None:
        return JsonResponse({"departments": []})  # Return empty list instead of error

    school = request.user.school
    departments = Department.objects.filter(school=school).values("id", "name")
    return JsonResponse({"departments": list(departments)})


@login_required
def get_teachers(request):
    """Fetch teachers belonging to the logged-in user's school."""
    user_school = request.user.school

    if not user_school:
        return JsonResponse({"teachers": []})  # Return an empty list if no school is linked

    teachers = Teacher.objects.filter(school=user_school).values("id", "user__first_name", "user__last_name")
    return JsonResponse({"teachers": list(teachers)})


@login_required
def get_classes_by_department(request):
    """Fetch classes based on department, ensuring it belongs to the user's school."""
    department_id = request.GET.get("department_id")
    user_school = request.user.school

    if not department_id:
        return JsonResponse({"error": "Department ID is required"}, status=400)

    try:
        # ✅ Ensure department is actually linked to the user's school
        department = Department.objects.get(id=department_id, schools=user_school)

        # ✅ Restrict classes to this department AND the current user's school
        classes = ClassGroup.objects.filter(
            department=department,
            school=user_school
        ).values("id", "name")

        return JsonResponse({"classes": list(classes)})
    except Department.DoesNotExist:
        return JsonResponse({"error": "Invalid department selection"}, status=400)


@login_required
def get_teacher_classes(request):
    teacher_id = request.GET.get('teacher_id')
    user_school = request.user.school

    if not teacher_id or not user_school:
        return JsonResponse({'error': 'Missing teacher or school info'}, status=400)

    teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)

    # Get all class assignments for the teacher
    class_teachers = ClassTeacher.objects.select_related('assigned_class').filter(teacher=teacher)

    classes = [
        {
            'id': ct.assigned_class.id,
            'name': ct.assigned_class.name
        } for ct in class_teachers
    ]

    return JsonResponse({'classes': classes})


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
def get_available_terms(request):
    """Returns available academic terms and years in an object format with 'id' and 'name'."""
    
    academic_year_str = request.GET.get("academic_year", "2024/2025")  # Default to current year format
    if "/" in academic_year_str:
        try:
            base_year = int(academic_year_str.split("/")[0])  # Extract base year (e.g., 2024)
        except ValueError:
            return JsonResponse({"error": "Invalid academic year format"}, status=400)
    else:
        try:
            base_year = int(academic_year_str)  # Fallback if single year is provided
            academic_year_str = f"{base_year}/{base_year + 1}"
        except ValueError:
            return JsonResponse({"error": "Invalid academic year format"}, status=400)

    academic_years = [{"id": year, "name": f"{year}/{year+1}"} for year in range(2020, 2050)]
    terms = [{"id": i + 1, "name": term} for i, term in enumerate(["Term 1", "Term 2", "Term 3"])]

    return JsonResponse({"terms": terms, "academic_years": academic_years, "selected_academic_year": academic_year_str})




@login_required
def get_departments(request):
    """Fetch departments belonging to the logged-in user's school."""
    if not hasattr(request.user, "school") or request.user.school is None:
        return JsonResponse({"error": "User has no associated school."}, status=400)
    
    school = request.user.school
    departments = Department.objects.filter(schools=school).values("id", "name")
    return JsonResponse({"departments": list(departments)})


# ----------------- CLASS MANAGEMENT -----------------------

def class_management(request):
    teachers = Teacher.objects.all()  # Get teachers
    classes = ClassGroup.objects.all()  # Get classes
    subjects = Subject.objects.all()  # Get classes

    return render(request, 'school/class_management.html', {
        'teachers': teachers,
        'classes': classes,
        'subjects': subjects,
    })


@login_required
def add_class_to_department(request):
    if request.method == "POST":
        department_id = request.POST.get("department")
        class_name = request.POST.get("class_name")

        if not department_id or not class_name:
            return JsonResponse({"error": "Department and class name are required."}, status=400)

        try:
            # Get the logged-in user's school
            user_school = request.user.school  

            # Ensure department belongs to the user's school
            department = Department.objects.get(id=department_id, schools=user_school)

            # Create the class and assign it to both the department and school
            new_class = ClassGroup.objects.create(name=class_name, department=department, school=user_school)

            return JsonResponse({"message": f"Class '{new_class.name}' added to {department.name} successfully!"})

        except Department.DoesNotExist:
            return JsonResponse({"error": "Department not found or does not belong to your school."}, status=404)

    return JsonResponse({"error": "Invalid request."}, status=400)


@login_required
def assign_teacher_to_class(request):
    """Assign a teacher to a class while preventing conflicts with subject teacher roles."""
    user_school = request.user.school
    if not user_school:
        return JsonResponse({"error": "User is not associated with any school"}, status=400)

    if request.method == 'POST':
        teacher_id = request.POST.get('teacher')
        department_id = request.POST.get('department')
        class_id = request.POST.get('class')

        # 🎯 Validate teacher, department, and class
        teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)
        department = get_object_or_404(Department, id=department_id, schools=user_school)
        class_obj = get_object_or_404(ClassGroup, id=class_id, department=department, school=user_school)

        # 🚨 Prevent assigning a class if the teacher is already a subject teacher
        if teacher.assigned_subjects.exists():
            return JsonResponse({"error": "Teacher is already assigned as a subject teacher and cannot be a class teacher."}, status=400)

        # ✅ Assign the teacher to the class
        ClassTeacher.objects.get_or_create(teacher=teacher, assigned_class=class_obj)

        return JsonResponse({"message": "Teacher assigned successfully!"})

    return JsonResponse({"error": "Invalid request method"}, status=400)



@login_required
def remove_teacher_from_class(request):
    """Remove a teacher from a class and return teachers with their assigned classes."""
    user_school = request.user.school
    if not user_school:
        return JsonResponse({"error": "User is not associated with any school"}, status=400)

    if request.method == 'POST':
        teacher_id = request.POST.get('remove-teacher')
        class_id = request.POST.get('remove-class')

        # Validate teacher and class within the same school
        teacher = get_object_or_404(Teacher, id=teacher_id, school=user_school)
        class_obj = get_object_or_404(ClassGroup, id=class_id, department__schools=user_school)

        # Delete association
        deleted_count, _ = ClassTeacher.objects.filter(
            teacher=teacher, assigned_class=class_obj
        ).delete()

        if deleted_count > 0:
            return JsonResponse({"message": "Teacher removed successfully!"})
        else:
            return JsonResponse({"error": "Teacher was not assigned to this class"}, status=400)

    # GET request: return all teachers with their assigned classes
    teachers = Teacher.objects.filter(school=user_school).select_related('user')
    teacher_ids = [t.id for t in teachers]

    # Fetch all ClassTeacher relations for these teachers in one query
    assignments = ClassTeacher.objects.filter(teacher_id__in=teacher_ids).select_related('assigned_class')

    # Map teacher_id -> list of assigned classes
    teacher_classes_map = {}
    for assign in assignments:
        teacher_classes_map.setdefault(assign.teacher_id, []).append({
            "id": assign.assigned_class.id,
            "name": assign.assigned_class.name,
        })

    # Build final data
    data = []
    for teacher in teachers:
        data.append({
            "id": teacher.id,
            "first_name": teacher.user.first_name,
            "last_name": teacher.user.last_name,
            "assigned_classes": teacher_classes_map.get(teacher.id, [])
        })

    return JsonResponse({"teachers": data})



# ------------------ TEACHER MANAGEMENT --------------------

def teacher_management(request):
    school = request.user.school  # Assuming User has a ForeignKey to School
    departments = Department.objects.filter(schools=school)

    return render(request, 'school/teacher_management.html', {
        'departments': departments
    })


@login_required
def manual_upload(request):
    if request.method != "POST":
        return JsonResponse({"error": "Invalid request method."}, status=405)

    data = request.POST.copy()  # make a mutable copy so we can normalize values
    errors = {}

    required_fields = [
        "staff_id", "license_number", "first_name", "last_name",
        "sex", "email", "phone_number", "password1", "password2"
    ]

    # Check for required fields (custom handling for sex)
    for field in required_fields:
        if not data.get(field):
            if field == "sex":
                errors["sex"] = "Please select Male or Female."
            else:
                errors[field] = "This field is required."

    # Normalize and validate sex choice if provided
    if data.get("sex"):
        data["sex"] = data["sex"].strip().lower()
        allowed_sex_values = [choice[0] for choice in User.SEX_CHOICES]  # ['male', 'female']
        if data["sex"] not in allowed_sex_values:
            errors["sex"] = "Sex must be either Male or Female."

    # Validate password match
    if data.get("password1") != data.get("password2"):
        errors["password"] = "Passwords do not match."

    # Validate phone number
    phone_number = data.get("phone_number", "")
    phone_validator = RegexValidator(
        r'^\+?1?\d{9,15}$', 'Enter a valid phone number.'
    )
    try:
        phone_validator(phone_number)
    except ValidationError as e:
        errors["phone_number"] = str(e)

    # Check for unique email
    if User.objects.filter(email=data.get("email")).exists():
        errors["email"] = "A user with this email already exists."

    if errors:
        return JsonResponse({"success": False, "errors": errors}, status=400)

    # Proceed to create user
    user = User.objects.create(
        first_name=data.get("first_name"),
        last_name=data.get("last_name"),
        email=data.get("email"),
        phone_number=phone_number,
        password=make_password(data.get("password1")),
        staff_id=data.get("staff_id"),
        license_number=data.get("license_number"),
        sex=data.get("sex"),  # normalized to lowercase
        role="teacher",
        school=request.user.school,
        district=request.user.district,
        circuit=request.user.circuit,
    )

    return JsonResponse({"success": True, "message": "Teacher registered successfully!"})


@login_required
def bulk_upload_teachers(request):
    """Handles bulk teacher upload via CSV or Excel, ensuring validation."""
    if request.method == "POST" and request.FILES.get("file"):
        file = request.FILES["file"]
        file_extension = os.path.splitext(file.name)[1].lower()

        # Validate file type
        if file_extension not in [".csv", ".xls", ".xlsx"]:
            return JsonResponse({"success": False, "error": "Invalid file type! Only .csv, .xls, and .xlsx files are allowed."}, status=400)

        # Save and load the file
        file_path = default_storage.save(f"uploads/{file.name}", file)
        df = load_file(file_extension, default_storage.path(file_path))
        if df is None:
            return JsonResponse({"success": False, "error": "Error reading the file. Ensure it's a valid CSV or Excel file."}, status=400)

        teachers_created, skipped_entries = process_bulk_teachers(df, request.user)

        response_data = {
            "success": True,
            "message": f"{teachers_created} teachers uploaded successfully!",
            "skipped_entries": skipped_entries,
        }
        if skipped_entries:
            response_data["warning"] = "Some rows were skipped due to validation errors."

        return JsonResponse(response_data)

    return JsonResponse({"success": False, "error": "Invalid request"}, status=400)


def load_file(file_extension, file_path):
    """Load CSV or Excel file into a pandas DataFrame."""
    try:
        if file_extension == ".csv":
            return pd.read_csv(file_path, dtype=str)
        return pd.read_excel(file_path, dtype=str)
    except Exception as e:
        logger.error(f"Error loading file: {str(e)}")
        return None


def process_bulk_teachers(df, user):
    """Process and create teacher records from the DataFrame."""
    required_columns = [
        "staff_id", "license_number", "first_name", "last_name",
        "sex", "email", "phone_number", "password1", "password2"
    ]
    if not all(col in df.columns for col in required_columns):
        raise ValueError("Invalid file format. Please use the provided template.")

    df = df.fillna("")
    teachers_created = 0
    skipped_entries = []

    existing_staff_ids = set(User.objects.values_list("staff_id", flat=True))
    existing_emails = set(User.objects.values_list("email", flat=True))
    allowed_sex_values = [choice[0] for choice in User.SEX_CHOICES]

    for index, row in df.iterrows():
        staff_id = str(row["staff_id"]).strip()
        sex = str(row["sex"]).strip().lower()
        email = str(row["email"]).strip().lower()
        phone_number = str(row["phone_number"]).strip()
        password1 = str(row["password1"]).strip()
        password2 = str(row["password2"]).strip()

        # Skip duplicates
        if staff_id in existing_staff_ids or email in existing_emails:
            skipped_entries.append(f"Row {index+2}: Duplicate staff_id ({staff_id}) or email ({email}).")
            continue

        # Validate row
        error = validate_teacher_row(staff_id, email, phone_number, password1, password2, sex, index + 2)
        if error:
            skipped_entries.append(error)
            continue

        # Create teacher user
        new_user = User(
            staff_id=staff_id,
            license_number=row["license_number"],
            email=email,
            first_name=row["first_name"],
            last_name=row["last_name"],
            sex=sex,
            phone_number=phone_number,
            role="teacher",
            school=user.school,
            circuit=user.circuit,
            district=user.district
        )
        new_user.set_password(password1)
        new_user.save()
        teachers_created += 1

    return teachers_created, skipped_entries


def validate_teacher_row(staff_id, email, phone_number, password1, password2, sex, row_num):
    """Validate a single teacher row."""
    allowed_sex_values = [choice[0] for choice in User.SEX_CHOICES]

    # Required fields
    if not all([staff_id, email, phone_number, password1, password2, sex]):
        return f"Row {row_num}: Missing required fields."

    # Sex validation
    sex = sex.strip().lower()
    if sex not in allowed_sex_values:
        return f"Row {row_num}: Sex must be either Male or Female."

    # Email format
    try:
        validate_email(email)
    except ValidationError:
        return f"Row {row_num}: Invalid email format ({email})."

    # Phone number format
    if not phone_number.isdigit() or len(phone_number) < 10:
        return f"Row {row_num}: Invalid phone number ({phone_number})."

    # Password checks
    if password1 != password2:
        return f"Row {row_num}: Passwords do not match."
    if len(password1) < 8:
        return f"Row {row_num}: Password too short (minimum 8 characters)."

    return None


def load_file(file_extension, file_path):
    """Load CSV or Excel file into a pandas DataFrame."""
    try:
        if file_extension == ".csv":
            return pd.read_csv(file_path, dtype=str)
        return pd.read_excel(file_path, dtype=str)
    except Exception as e:
        logger.error(f"Error loading file: {str(e)}")
        return None


def process_bulk_teachers(df, user):
    """Process and create teacher records from the DataFrame."""
    required_columns = [
        "staff_id", "license_number", "first_name", "last_name",
        "sex", "email", "phone_number", "password1", "password2"
    ]
    if not all(col in df.columns for col in required_columns):
        raise ValueError("Invalid file format. Please use the provided template.")

    df = df.fillna("")
    teachers_created = 0
    skipped_entries = []

    existing_staff_ids = set(User.objects.values_list("staff_id", flat=True))
    existing_emails = set(User.objects.values_list("email", flat=True))
    allowed_sex_values = [choice[0] for choice in User.SEX_CHOICES]

    for index, row in df.iterrows():
        staff_id = str(row["staff_id"]).strip()
        sex = str(row["sex"]).strip().lower()
        email = str(row["email"]).strip().lower()
        phone_number = str(row["phone_number"]).strip()
        password1 = str(row["password1"]).strip()
        password2 = str(row["password2"]).strip()

        # Skip duplicates
        if staff_id in existing_staff_ids or email in existing_emails:
            skipped_entries.append(f"Row {index+2}: Duplicate staff_id ({staff_id}) or email ({email}).")
            continue

        # Validate row
        error = validate_teacher_row(staff_id, email, phone_number, password1, password2, sex, index + 2)
        if error:
            skipped_entries.append(error)
            continue

        # Create teacher user
        new_user = User(
            staff_id=staff_id,
            license_number=row["license_number"],
            email=email,
            first_name=row["first_name"],
            last_name=row["last_name"],
            sex=sex,
            phone_number=phone_number,
            role="teacher",
            school=user.school,
            circuit=user.circuit,
            district=user.district
        )
        new_user.set_password(password1)
        new_user.save()
        teachers_created += 1

    return teachers_created, skipped_entries


def validate_teacher_row(staff_id, email, phone_number, password1, password2, sex, row_num):
    """Validate a single teacher row."""
    allowed_sex_values = [choice[0] for choice in User.SEX_CHOICES]

    # Required fields
    if not all([staff_id, email, phone_number, password1, password2, sex]):
        return f"Row {row_num}: Missing required fields."

    # Sex validation
    sex = sex.strip().lower()
    if sex not in allowed_sex_values:
        return f"Row {row_num}: Sex must be either Male or Female."

    # Email format
    try:
        validate_email(email)
    except ValidationError:
        return f"Row {row_num}: Invalid email format ({email})."

    # Phone number format
    if not phone_number.isdigit() or len(phone_number) < 10:
        return f"Row {row_num}: Invalid phone number ({phone_number})."

    # Password checks
    if password1 != password2:
        return f"Row {row_num}: Passwords do not match."
    if len(password1) < 8:
        return f"Row {row_num}: Password too short (minimum 8 characters)."

    return None



def download_teacher_template(request, file_format):
    """
    Generate a bulk teacher upload template with:
    - Styled teal header row (white bold centered text)
    - Dropdown for 'Sex'
    - Phone Number column formatted as text (preserve leading 0)
    - Email validation (must contain @ and .)
    - Auto-fit columns
    - Frozen header row
    """

    headers = [
        "Staff ID",          # staff_id
        "License Number",    # license_number
        "First Name",        # first_name
        "Last Name",         # last_name
        "Sex",               # sex ('Male' or 'Female')
        "Email",             # email
        "Phone Number",      # phone_number
        "Password",          # password1
        "Confirm Password"   # password2
    ]

    if file_format.lower() == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="bulk_teacher_upload_template.csv"'
        writer = csv.writer(response)
        writer.writerow(headers)
        return response

    elif file_format.lower() in ["xls", "xlsx", "excel"]:
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="bulk_teacher_upload_template.xlsx"'

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Teacher Template"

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

        # Pre-fill 50 rows (adjustable)
        for row in range(2, 52):
            sheet.append(["", "", "", "", "", "", "", "", ""])

            # ✅ Sex column (E) -> Center align
            sex_cell = sheet.cell(row=row, column=5)
            sex_cell.alignment = Alignment(horizontal="center")

            # ✅ Phone Number column (G) -> Text format
            phone_cell = sheet.cell(row=row, column=7)
            phone_cell.number_format = "@"

        # 📌 Dropdown validation for 'Sex' (Column E)
        dv_sex = DataValidation(type="list", formula1='"Male,Female"', allow_blank=True)
        dv_sex.prompt = "Select either Male or Female"
        dv_sex.error = "Invalid entry. Choose Male or Female."
        sheet.add_data_validation(dv_sex)
        dv_sex.add(f"E2:E51")

        # 📌 Email validation (Column F) -> must contain @ and .
        # Excel formula: =AND(ISNUMBER(SEARCH("@",F2)),ISNUMBER(SEARCH(".",F2)))
        dv_email = DataValidation(
            type="custom",
            formula1='=AND(ISNUMBER(SEARCH("@",F2)),ISNUMBER(SEARCH(".",F2)))',
            allow_blank=True
        )
        dv_email.prompt = "Enter a valid email address (must contain @ and .)"
        dv_email.error = "Invalid email format."
        sheet.add_data_validation(dv_email)
        dv_email.add(f"F2:F51")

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

    else:
        return HttpResponse("Invalid file format. Use 'csv' or 'excel'.", status=400)



    

#-------------- PERFORMANCE ANALYSIS -------------------
def school_performance_analysis(request):
    context = get_school_performance_context(request)
    return render(request, 'school/school_performance_analysis.html', context)



@login_required
def get_school_performance_context(request):
    """Generates school-wide performance analysis including departmental class performance."""
    try:
        # 1️⃣ Authorization check
        user = request.user
        if not hasattr(user, 'school') or user.role != 'headteacher':
            return redirect("homepage")

        school = user.school

        # -----------------------------
        # 2️⃣ Determine academic year & term using helper
        # -----------------------------
        # Check if GET param overrides default year
        academic_year_str = request.GET.get("academic_year")
        default_year = None
        if academic_year_str:
            try:
                default_year = int(academic_year_str.split("/")[0])
            except (ValueError, IndexError):
                pass

        # Use helper to get smart defaults
        selected_term, academic_year = get_smart_term(default_year)

        # -----------------------------
        # 3️⃣ Load available terms & academic years for filters
        # -----------------------------
        academic_years = [{"id": year, "name": f"{year}/{year+1}"} for year in range(2020, 2050)]
        terms = [{"id": i+1, "name": term} for i, term in enumerate(["Term 1", "Term 2", "Term 3"])]

        valid_years = [ay["name"] for ay in academic_years]
        all_terms = [t["name"] for t in terms]

        # Validate GET params (fall back to helper defaults)
        academic_year = academic_year if academic_year in valid_years else valid_years[0]
        selected_term = selected_term if selected_term in all_terms else all_terms[0]

        # -----------------------------
        # 4️⃣ Department filters
        # -----------------------------
        department_filter_raw = request.GET.get("department", "all")
        departments_response = get_departments(request)
        departments_json = json.loads(departments_response.content)
        available_departments = [dept['name'] for dept in departments_json.get('departments', [])]
        if not available_departments:
            available_departments = ["KG", "Lower Primary", "Upper Primary", "JHS"]

        department_filter = "all"
        if department_filter_raw and department_filter_raw != "all":
            dept_variations = {}
            for dept in available_departments:
                dept_variations[dept.lower()] = dept
                dept_variations[slugify(dept)] = dept
                if dept == "KG":
                    dept_variations["kindergarten"] = dept
                    dept_variations["k.g"] = dept
                elif "Primary" in dept:
                    dept_variations[dept.replace(" ", "").lower()] = dept

            normalized_input = department_filter_raw.lower().strip()
            department_filter = dept_variations.get(normalized_input) or \
                                dept_variations.get(slugify(normalized_input)) or \
                                "all"

        # -----------------------------
        # 5️⃣ Marks query
        # -----------------------------
        marks_query = StudentMark.objects.filter(
            academic_year=academic_year,
            term=selected_term,
            student__school=school,
            mark__isnull=False
        ).select_related(
            "subject",
            "class_group",
            "class_group__department",
            "student",
            "teacher"
        )

        if department_filter != "all":
            marks_query = marks_query.filter(
                Q(class_group__department__name=department_filter) |
                Q(class_group__name__startswith=department_filter.split()[0])
            )

        # -----------------------------
        # 6️⃣ Initialize data structures
        # -----------------------------
        departments = {
            dept: {
                'classes': set(),
                'subjects': set(),
                'teachers': set(),
                'student_count': 0
            }
            for dept in available_departments
        }

        grouped_data = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        gender_performance = defaultdict(lambda: defaultdict(list))
        class_performance = defaultdict(lambda: defaultdict(list))
        subject_distribution = defaultdict(list)
        top_performers = defaultdict(list)
        at_risk_students = defaultdict(list)
        student_averages = defaultdict(list)

        # -----------------------------
        # 7️⃣ Process marks data
        # -----------------------------
        for mark in marks_query:
            student = mark.student
            subject = mark.subject
            class_group = mark.class_group
            if not all([class_group, subject, student]):
                continue
            try:
                score = float(mark.mark)
            except (TypeError, ValueError):
                continue

            # Determine department
            dept_name = class_group.department.name if class_group.department else None
            if not dept_name:
                for dept in available_departments:
                    if dept in class_group.name:
                        dept_name = dept
                        break
                if not dept_name:
                    continue

            class_name = class_group.name
            subject_name = subject.name
            gender = student.sex if student.sex else 'Other'

            departments[dept_name]['classes'].add(class_name)
            departments[dept_name]['subjects'].add(subject_name)
            if mark.teacher and hasattr(mark.teacher, 'user'):
                try:
                    departments[dept_name]['teachers'].add(mark.teacher.user.get_full_name())
                except Exception:
                    pass

            grouped_data[dept_name][class_name][subject_name].append(mark)
            gender_performance[dept_name][subject_name].append((gender, score))
            class_performance[dept_name][subject_name].append((class_name, score))
            subject_distribution[subject_name].append(score)
            student_key = f"{dept_name}-{class_name}-{student.id}"
            student_averages[student_key].append(score)

        # -----------------------------
        # 8️⃣ Process gender and class performance
        # -----------------------------
        processed_gender_data = {}
        for dept, data in departments.items():
            processed_gender_data[dept] = {'labels': [], 'Male': [], 'Female': [], 'Other': []}
            for subject in sorted(data['subjects']):
                scores = gender_performance[dept].get(subject, [])
                processed_gender_data[dept]['labels'].append(subject)
                male_scores = [s for g, s in scores if g == 'Male']
                female_scores = [s for g, s in scores if g == 'Female']
                other_scores = [s for g, s in scores if g not in ['Male', 'Female']]
                processed_gender_data[dept]['Male'].append(round(sum(male_scores)/len(male_scores), 2) if male_scores else 0)
                processed_gender_data[dept]['Female'].append(round(sum(female_scores)/len(female_scores), 2) if female_scores else 0)
                processed_gender_data[dept]['Other'].append(round(sum(other_scores)/len(other_scores), 2) if other_scores else 0)

        processed_class_data = {}
        for dept, data in departments.items():
            processed_class_data[dept] = {'labels': sorted(data['subjects']), 'datasets': {}}
            for class_name in sorted(data['classes']):
                class_data = []
                for subject in processed_class_data[dept]['labels']:
                    subject_scores = [s for c, s in class_performance[dept].get(subject, []) if c == class_name]
                    avg = round(sum(subject_scores)/len(subject_scores), 2) if subject_scores else 0
                    class_data.append(avg)
                processed_class_data[dept]['datasets'][class_name] = class_data

        processed_distribution = {}
        for subject, scores in subject_distribution.items():
            processed_distribution[subject] = {
                '90-100': len([s for s in scores if 90 <= s <= 100]),
                '80-89': len([s for s in scores if 80 <= s < 90]),
                '70-79': len([s for s in scores if 70 <= s < 80]),
                '60-69': len([s for s in scores if 60 <= s < 70]),
                '55-59': len([s for s in scores if 55 <= s < 60]),
                '50-54': len([s for s in scores if 50 <= s < 55]),
                '45-49': len([s for s in scores if 45 <= s < 50]),
                '40-44': len([s for s in scores if 40 <= s < 45]),
                '0-39': len([s for s in scores if s < 40]),
            }

        # -----------------------------
        # 9️⃣ Process top/at-risk students
        # -----------------------------
        top_performers = defaultdict(list)
        at_risk_students = defaultdict(list)
        for student_key, scores in student_averages.items():
            dept_name, class_name, student_id = student_key.split('-')
            try:
                student = Student.objects.get(id=student_id)
                avg_score = sum(scores) / len(scores) if scores else 0
                student_marks = marks_query.filter(student=student)
                subject_scores = {mark.subject.name: float(mark.mark) for mark in student_marks if mark.subject}
                if avg_score >= 70:
                    strengths = [subj for subj, score in subject_scores.items() if score >= 80][:3]
                    top_performers[dept_name].append({'class': class_name, 'name': str(student), 'avg': round(avg_score, 2), 'strengths': strengths})
                elif avg_score < 50:
                    weaknesses = [subj for subj, score in subject_scores.items() if score < 50][:3]
                    at_risk_students[dept_name].append({'class': class_name, 'name': str(student), 'avg': round(avg_score, 2), 'concerns': weaknesses})
            except Student.DoesNotExist:
                continue

        for dept in top_performers:
            top_performers[dept] = sorted(top_performers[dept], key=lambda x: x['avg'], reverse=True)[:3]
        for dept in at_risk_students:
            at_risk_students[dept] = sorted(at_risk_students[dept], key=lambda x: x['avg'])[:3]

        # -----------------------------
        # 10️⃣ Student counts per department
        # -----------------------------
        assessed_student_ids = marks_query.values_list('student_id', flat=True).distinct()
        department_student_counts = defaultdict(int)
        for class_group in ClassGroup.objects.filter(school=school).select_related('department'):
            dept_name = class_group.department.name if class_group.department else None
            if not dept_name:
                for dept in available_departments:
                    if dept in class_group.name:
                        dept_name = dept
                        break
            if not dept_name:
                continue
            student_count = Student.objects.filter(
                id__in=assessed_student_ids,
                class_history__class_group=class_group,
                class_history__is_current=True
            ).distinct().count()
            department_student_counts[dept_name] += student_count

        for dept in departments:
            departments[dept]['student_count'] = department_student_counts.get(dept, 0)

        # -----------------------------
        # 11️⃣ Final metrics and context
        # -----------------------------
        total_students = len(assessed_student_ids)
        overall_avg = marks_query.aggregate(avg=Avg('mark'))['avg'] or 0
        pass_rate = marks_query.filter(mark__gte=50).count() / marks_query.count() * 100 if marks_query.count() > 0 else 0

        dept_iterable = available_departments if department_filter == "all" else [department_filter]

        context = {
            'academic_year': academic_year,
            'selected_term': selected_term,
            'department_filter': department_filter,
            'available_years': valid_years,
            'available_terms': all_terms,
            'available_departments': available_departments,
            'grouped_data': grouped_data,
            'total_students': total_students,
            'overall_avg': round(overall_avg, 2),
            'pass_rate': round(pass_rate, 2),
            'departments': {
                dept: {
                    'classes': sorted(departments[dept]['classes']),
                    'subjects': sorted(departments[dept]['subjects']),
                    'teachers': sorted(departments[dept]['teachers']),
                    'student_count': departments[dept]['student_count'],
                    'gender_data': processed_gender_data.get(dept, {'labels': [], 'Male': [], 'Female': [], 'Other': []}),
                    'class_data': {
                        'labels': processed_class_data.get(dept, {}).get('labels', []),
                        'datasets': processed_class_data.get(dept, {}).get('datasets', {})
                    },
                    'distribution_data': processed_distribution,
                    'top_performers': top_performers.get(dept, []),
                    'at_risk_students': at_risk_students.get(dept, [])
                }
                for dept in dept_iterable
            }
        }

        return context

    except Exception as e:
        logger.error(f"Error in performance view: {str(e)}", exc_info=True)
        return redirect("homepage")



@login_required
def download_school_performance_pdf(request):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=120, bottomMargin=50)
    elements = []
    styles = getSampleStyleSheet()
    subtitle_style = styles['Heading4']

    context = get_school_performance_context(request)
    year = context['selected_year']
    term = context['selected_term']
    departments = context["departments"]
    term_trend = context['term_trend']
    academic_trend = context['academic_trend']
    school_name = f"School: {request.user.school.name}"

    score_buckets = context["score_buckets"]

    # --- Department-wise Tables + Charts ---
    for dept, dept_data in departments.items():
        elements.append(Paragraph(f"{dept}", subtitle_style))
        table_data = [["Subject"] + dept_data["all_classes"]]

        for subject, class_scores in dept_data["subjects"].items():
            row = [subject] + [class_scores.get(cls, "-") for cls in dept_data["all_classes"]]
            table_data.append(row)

        max_cols = len(dept_data["all_classes"]) + 1
        col_widths = [100] + [(A4[0] - 120) / (max_cols - 1)] * (max_cols - 1)

        table = Table(table_data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),'...']))

        elements.extend([table, Spacer(1, 10)])

        # Collecting scores for each class and subject
        subjects = list(dept_data["subjects"].keys())
        class_names = dept_data["all_classes"]
        data = []
        for cls in class_names:
            row = [dept_data["subjects"][subj].get(cls, 0) or 0 for subj in subjects]
            data.append(row)

        if data and any(any(v > 0 for v in row) for row in data):
            fig, ax = plt.subplots(figsize=(8, 4))
            x = range(len(subjects))
            width = 0.8 / len(data)

            for i, row in enumerate(data):
                offset = i * width
                ax.bar([pos + offset for pos in x], row, width, label=class_names[i])

            ax.set_xticks([pos + width * (len(data)/2) for pos in x])
            ax.set_xticklabels(subjects, rotation=45, ha='right')
            ax.set_ylabel('Average Score')
            ax.set_title(f"{dept} Class-wise Subject Performance")
            ax.legend()

            img_buffer = io.BytesIO()
            plt.tight_layout()
            canvas = FigureCanvas(fig)
            canvas.print_png(img_buffer)
            plt.close(fig)

            img_buffer.seek(0)
            img = Image(img_buffer, width=480, height=240)
            elements.extend([img, Spacer(1, 20)])

    # --- Score Buckets Table ---
    elements.append(Paragraph("Score Distribution Buckets", subtitle_style))
    bucket_table_data = [
        ["Score Range", "Number of Students"],
        ["90-100", score_buckets["90-100"]],
        ["80-89", score_buckets["80-89"]],
        ["70-79", score_buckets["70-79"]],
        ["60-69", score_buckets["60-69"]],
        ["55-59", score_buckets["55-59"]],
        ["50-54", score_buckets["50-54"]],
        ["45-49", score_buckets["45-49"]],
        ["40-44", score_buckets["40-44"]],
        ["0-39", score_buckets["0-39"]],
    ]
    bucket_table = Table(bucket_table_data, colWidths=[120, 120])
    bucket_table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),'...']))
    elements.extend([bucket_table, Spacer(1, 20)])

    # --- Trend Tables ---
    def wrap_labels_and_values(data_dict):
        keys = list(data_dict.keys())
        values = [str(v) for v in data_dict.values()]
        return [keys, values]

    def get_fixed_col_widths(data_dict):
        keys = list(data_dict.keys())
        widths = []
        for key in keys:
            length = len(str(key))
            width = 140 if "School" in str(key) else max(60, length * 6)
            widths.append(width)
        return widths

    # --- Term Trend Table ---
    elements.append(Paragraph("Termly Performance Trend", subtitle_style))
    term_data = wrap_labels_and_values(term_trend)
    term_col_widths = get_fixed_col_widths(term_trend)
    term_table = Table(term_data, colWidths=term_col_widths)
    term_table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),'...']))
    elements.extend([term_table, Spacer(1, 20)])

    # --- Year Trend Table ---
    elements.append(Paragraph("Academic Year Performance Trend", subtitle_style))
    year_data = wrap_labels_and_values(academic_trend)
    year_col_widths = get_fixed_col_widths(academic_trend)
    year_table = Table(year_data, colWidths=year_col_widths)
    year_table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),'...']))
    elements.extend([year_table, Spacer(1, 20)])

    # --- Header/Footer --- 
    def draw_custom_header(c, school_name, academic_year, term):
        page_width, page_height = A4
        banner_color = colors.HexColor("#f2f2f2")
        text_color = colors.black

        c.setFillColor(banner_color)
        c.rect(0, page_height - 60, page_width, 60, fill=1, stroke=0)
        c.setFillColor(text_color)
        c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(page_width / 2, page_height - 35, "School Performance Report")

        c.setFont("Helvetica", 12)
        c.drawCentredString(page_width / 2, page_height - 52, school_name)

        c.setFillColor(banner_color)
        c.rect(0, 0, page_width, 50, fill=1, stroke=0)
        c.setFillColor(text_color)
        c.setFont("Helvetica", 8)
        c.drawCentredString(page_width / 2, 25, f"{academic_year} - {term} - School Performance")

    doc.build(elements, onFirstPage=draw_custom_header, onLaterPages=draw_custom_header)
    
    buffer.seek(0)
    safe_year = str(year).replace("/", "_")
    filename = f"{school_name}_Performance_{safe_year}_{term}.pdf"

    response = HttpResponse(buffer, content_type="application/pdf")
    response["Content-Disposition"] = f"attachment; filename={filename}"
    return response



#------------------- Submit Results -----------------------
@login_required
@user_passes_test(lambda u: u.role == "headteacher")
def headteacher_result_overview(request):
    school = request.user.school  # Assuming the user has a 'school' attribute

    grouped_results = (
        Result.objects
        .filter(school=school)  # Add filtering by school
        .values("academic_year", "term", "subject__id", "subject__name", "class_group__id", "class_group__name")
        .annotate(
            total_entries=Count("id"),
            latest_upload=Max("submitted_at"),
            status=F("status")
        )
        .order_by("-latest_upload")
    )

    # Process for template slugs
    files = []
    for f in grouped_results:
        f["year_slug"] = f["academic_year"].replace("/", "-")
        f["term_slug"] = slugify(f["term"])
        files.append(f)

    paginator = Paginator(files, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "school/result_review.html", {"page_obj": page_obj})


@login_required
@user_passes_test(lambda u: u.role == "headteacher")
def headteacher_view_result(request, year, term, subject_id, class_id):
    school = request.user.school
    year = str(year).replace('-', '/')
    term = term.replace('-', ' ').title()

    results = Result.objects.filter(
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id,
        school=school
    ).select_related("student", "subject", "class_group")

    if not results.exists():
        return render(request, "school/view_result.html", {
            "results": [],
            "subject": None,
            "class_group": None,
            "year": year,
            "term": term
        })

    subject = results[0].subject
    class_group = results[0].class_group

    ranked_results = sorted(results, key=lambda r: r.final_mark or 0, reverse=True)

    def get_remark(mark):
        if 90 <= mark <= 100:
            return "Distinction"
        elif 80 <= mark < 90:
            return "Excellent"
        elif 70 <= mark < 80:
            return "Very Good"
        elif 60 <= mark < 70:
            return "Good"
        elif 55 <= mark < 60:
            return "Credit"
        elif 50 <= mark < 55:
            return "Pass"
        elif 45 <= mark < 50:
            return "Weak Pass"
        elif 39 <= mark < 45:
            return "Unsatisfactory"
        return "Fail"

    entries = []
    for index, result in enumerate(ranked_results):
        mark = result.final_mark or 0
        entries.append({
            "result": result,
            "total_ca": result.total_ca,
            "ca_50": result.ca_50,
            "exam_50": result.exam_50,
            "final_mark": result.final_mark,
            "position": index + 1,
            "remark": get_remark(mark)
        })

    read_only = results.first().status == "Submitted"

    return render(request, "school/view_result.html", {
        "results": entries,
        "subject": subject,
        "class_group": class_group,
        "year": year,
        "term": term,
        "read_only": read_only
    })


@require_POST
@login_required
@user_passes_test(lambda u: u.role == "headteacher")
def submit_result(request):
    year = request.POST.get("year").replace("-", "/")
    term = request.POST.get("term").replace("-", " ").title()
    subject_id = request.POST.get("subject_id")
    class_id = request.POST.get("class_id")

    headteacher_school = request.user.school  

    # Fetch all matching results
    results = Result.objects.filter(
        school=headteacher_school,
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id
    )

    if not results.exists():
        return JsonResponse({"error": "No matching results found"}, status=400)

    # Check if any result is already submitted
    if results.filter(status="Submitted").exists():
        return JsonResponse({"error": "Result has already been submitted"}, status=400)

    # ✅ Update all matching results to "Submitted"
    results.update(status="Submitted", approved_at=timezone.now())

    # ✅ NOTIFICATION LOGIC: Send only **one** notification per submission
    siso = User.objects.filter(circuit=headteacher_school.circuit, role="siso").first()
    
    if siso:
        # Create a single notification for all results
        Notification.objects.create(
            sender=request.user,  
            recipient=siso,  
            message=f"{headteacher_school.name} has submitted results for {term} {year}.",  
            is_read=False  
        )

    return JsonResponse({"success": "Results submitted successfully"}, status=200)

@require_POST
@login_required
@user_passes_test(lambda u: u.role == "headteacher")
def query_result(request):
    year = request.POST.get("year").replace("-", "/")
    term = request.POST.get("term").replace("-", " ").title()
    subject_id = request.POST.get("subject_id")
    class_id = request.POST.get("class_id")
    reason = request.POST.get("reason", "")

    result = Result.objects.filter(
        academic_year=year,
        term=term,
        subject_id=subject_id,
        class_group_id=class_id
    ).first()

    if result:
        result.status = "Queried"
        result.query_reason = reason
        result.save()

    return redirect("school:headteacher_result_overview")


@login_required
def get_headteacher_notifications(request):
    """Fetch notifications for the logged-in Headteacher."""
    user = request.user

    # Ensure only Headteachers can access
    if user.role.lower() != "headteacher":
        return JsonResponse({"error": "Unauthorized"}, status=403)

    # Fetch unread notifications for the Headteacher
    notifications = Notification.objects.filter(recipient=user).order_by('-created_at')

    notifications_data = [
        {
            "id": n.id,
            "message": n.message,
            "sender": f"{n.sender.first_name} {n.sender.last_name}" if n.sender.first_name else n.sender.staff_id,
            "sent_at": n.created_at.strftime('%Y-%m-%d %H:%M:%S'),
            "read": n.read
        }
        for n in notifications
    ]

    return JsonResponse({"notifications": notifications_data}, status=200)

@login_required
def mark_notification_as_read(request, notification_id):
    """Mark a notification as read for Headteacher."""
    try:
        notification = Notification.objects.get(id=notification_id, recipient=request.user)
        notification.read = True
        notification.save()
        return JsonResponse({"success": "Notification marked as read"}, status=200)
    except Notification.DoesNotExist:
        return JsonResponse({"error": "Notification not found"}, status=404)


#---------------- TEACHER ATTENDANCE ----------------------
@login_required
@require_POST
def clock_in(request):
    user = request.user

    if user.role not in ['teacher', 'headteacher']:
        return JsonResponse({'error': 'You are not authorized to clock in.'}, status=403)

    profile = getattr(user, 'teacher_profile', None) or getattr(user, 'headteacher_profile', None)
    if not profile:
        return JsonResponse({'error': 'Profile not found.'}, status=403)

    academic_year = request.POST.get('academic_year')
    term = request.POST.get('term')

    if not academic_year or not term:
        return JsonResponse({'error': 'Academic year and term are required.'}, status=400)

    today = timezone.localdate()
    now = localtime()

    if today.weekday() >= 5: 
        return JsonResponse({'error': 'Clock-in is only allowed on weekdays.'}, status=400)

    if not (time(6, 0) <= now.time() < time(15, 0)):
        return JsonResponse({'error': 'Clock-in allowed only between 6:00AM and 3:00PM.'}, status=400)

    attendance, created = TeacherAttendance.objects.get_or_create(
        teacher=profile,
        date=today,
        academic_year=academic_year,
        term=term,
        defaults={'check_in_time': now}
    )

    if not created and attendance.check_in_time:
        return JsonResponse({'message': 'You have already clocked in today.'})

    if not attendance.check_in_time:
        attendance.check_in_time = now
        attendance.save()


    if user.role == 'teacher' and profile.school and profile.school.headteacher:
        Notification.objects.create(
            sender=user,
            recipient=profile.school.headteacher,
            message=f"{f"{user.first_name} {user.last_name}",} clocked in at {now.strftime('%I:%M %p')} and awaits confirmation."
        )

    return JsonResponse({
        'message': 'Clock-in recorded. Awaiting headteacher confirmation.',
        'time': now.strftime('%I:%M %p')
    })


@login_required
@require_POST
def clock_out(request):
    user = request.user

    profile = getattr(user, 'teacher_profile', None) or getattr(user, 'headteacher_profile', None)
    if not profile:
        return JsonResponse({'error': 'You are not authorized to clock out.'}, status=403)

    academic_year = request.POST.get('academic_year')
    term = request.POST.get('term')

    if not academic_year or not term:
        return JsonResponse({'error': 'Academic year and term are required.'}, status=400)

    today = timezone.now().date()

    try:
        attendance = TeacherAttendance.objects.get(
            teacher=profile,
            date=today,
            academic_year=academic_year,
            term=term
        )
    except TeacherAttendance.DoesNotExist:
        return JsonResponse({'error': 'No clock-in record found for today.'}, status=404)

    if attendance.check_out_time:
        return JsonResponse({'message': 'You have already clocked out today.'})

    now = timezone.now()
    attendance.check_out_time = now
    attendance.save()

    return JsonResponse({'message': 'Clock-out successful.', 'time': localtime(now).strftime('%H:%M')})


@login_required
def get_today_clock_status(request):
    user = request.user

    if user.role not in ['teacher', 'headteacher']:
        return JsonResponse({'error': 'Unauthorized'}, status=403)

    profile = getattr(user, 'teacher_profile', None) or getattr(user, 'headteacher_profile', None)
    if not profile:
        return JsonResponse({'error': 'Profile not found'}, status=403)

    today = timezone.localdate()

    try:
        attendance = TeacherAttendance.objects.get(teacher=profile, date=today)
        return JsonResponse({
            'clock_in': attendance.check_in_time.strftime('%H:%M') if attendance.check_in_time else None,
            'clock_out': attendance.check_out_time.strftime('%H:%M') if attendance.check_out_time else None,
        })
    except TeacherAttendance.DoesNotExist:
        return JsonResponse({'clock_in': None, 'clock_out': None})
    


@require_POST
@login_required
def confirm_clock_in(request):
    user = request.user

    if user.role != 'headteacher':
        return JsonResponse({'error': 'Only headteachers can confirm clock-ins.'}, status=403)

    attendance_id = request.POST.get("attendance_id")
    try:
        attendance = TeacherAttendance.objects.get(id=attendance_id)

        if attendance.confirmed_by_headteacher:
            return JsonResponse({'message': 'Already confirmed.'})

        attendance.confirmed_by_headteacher = user
        attendance.confirmation_time = now()
        attendance.save()

        return JsonResponse({"success": True, "confirmed_at": attendance.confirmation_time.strftime('%I:%M %p')})
    except TeacherAttendance.DoesNotExist:
        return JsonResponse({"error": "Attendance record not found."}, status=404)


@login_required
def attendance_dashboard_view(request):
    user = request.user
    if not hasattr(user, 'school'):
        return redirect("homepage")
    school = user.school

    # --- 0️⃣ Get academic year & term using smart helper ---
    academic_year_param = request.GET.get("academic_year")
    default_year = None
    if academic_year_param:
        try:
            default_year = int(academic_year_param.split("/")[0])
        except (ValueError, IndexError):
            pass

    selected_term, selected_academic_year = get_smart_term(default_year)

    # Allow GET params to override if valid
    available_years = [f"{y}/{y+1}" for y in range(2020, 2050)]
    available_terms = ["Term 1", "Term 2", "Term 3"]
    selected_academic_year = academic_year_param if academic_year_param in available_years else selected_academic_year
    term_param = request.GET.get("term")
    selected_term = term_param if term_param in available_terms else selected_term

    # --- TermConfig ---
    term_config = TermConfig.objects.filter(
        school=school,
        academic_year=selected_academic_year,
        term=selected_term
    ).first()
    if not term_config:
        return render(request, 'school/attendance_dashboard.html', {
            'error': f'No active term found for {selected_academic_year} {selected_term}',
            'academic_years': available_years,
            'terms': available_terms,
            'selected_academic_year': selected_academic_year,
            'selected_term': selected_term
        })

    # --- Calculate Academic Weeks ---
    def calculate_academic_weeks(start_date, end_date):
        weeks = []
        current_date = start_date
        week_number = 1

        if current_date.weekday() == 6:  # Sunday
            current_date += timedelta(days=1)
        elif current_date.weekday() == 5:  # Saturday
            current_date += timedelta(days=2)

        while current_date <= end_date:
            week_start = current_date
            days_until_friday = (4 - week_start.weekday()) % 7
            week_end = min(week_start + timedelta(days=days_until_friday), end_date)
            weeks.append({
                'number': week_number,
                'start': week_start,
                'end': week_end,
                'label': f"Week {week_number} ({week_start.strftime('%b %d')} - {week_end.strftime('%b %d')})"
            })
            current_date = week_end + timedelta(days=3)  # next Monday
            week_number += 1

        return weeks

    academic_weeks = calculate_academic_weeks(term_config.start_date, term_config.end_date)

    today = now().date()

    # --- Teacher Attendance Summary ---
    teacher_attendance_counts = (
        TeacherAttendance.objects.filter(
            teacher__school=school,
            academic_year=selected_academic_year,
            term=selected_term
        )
        .values("teacher__user__first_name", "teacher__user__last_name")
        .annotate(
            present_days=Count("id", filter=Q(was_present=True)),
            late_days=Count("id", filter=Q(is_late=True)),
            absent_days=Count("id", filter=Q(was_present=False))
        )
        .order_by("teacher__user__first_name")
    )

    # --- Population statistics ---
    total_students = Student.objects.filter(school=school).count()
    total_teachers = Teacher.objects.filter(school=school).count()
    male_students = Student.objects.filter(school=school, sex='Male').count()
    female_students = Student.objects.filter(school=school, sex='Female').count()
    male_teachers = Teacher.objects.filter(school=school, user__sex='male').count()
    female_teachers = Teacher.objects.filter(school=school, user__sex='female').count()
    total_population = total_students + total_teachers

    donut_data = {
        'total_population': total_population,
        'male_teachers_pct': round((male_teachers / total_teachers) * 100, 1) if total_teachers else 0,
        'female_teachers_pct': round((female_teachers / total_teachers) * 100, 1) if total_teachers else 0,
        'male_students_pct': round((male_students / total_students) * 100, 1) if total_students else 0,
        'female_students_pct': round((female_students / total_students) * 100, 1) if total_students else 0,
        'male_teachers': male_teachers,
        'female_teachers': female_teachers,
        'male_students': male_students,
        'female_students': female_students,
    }

    # --- Attendance Cards ---
    total_days = (term_config.end_date - term_config.start_date).days + 1
    holidays_count = term_config.holidays.count()
    events_count = term_config.events.count()

    current_week = None
    for week in academic_weeks:
        if week['start'] <= today <= week['end']:
            current_week = week
            break

    weekly_attendance_total = StudentAttendance.objects.filter(
        class_id__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        date__lte=today
    ).count()

    present_today = StudentAttendance.objects.filter(
        class_id__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        date=today,
        was_present=True
    ).count()
    absent_today = StudentAttendance.objects.filter(
        class_id__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        date=today,
        was_present=False
    ).count()

    total_teacher_attendance = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term
    ).count()
    clock_in_count = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        check_in_time__isnull=False
    ).count()
    clock_in_rate = round((clock_in_count / total_teacher_attendance) * 100, 1) if total_teacher_attendance else 0
    punctuality_count = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        was_present=True,
        is_late=False
    ).count()
    punctuality_rate = round((punctuality_count / total_teacher_attendance) * 100, 1) if total_teacher_attendance else 0

    attendance_cards = {
        'total_days': total_days,
        'holidays': holidays_count,
        'events': events_count,
        'weekly_attendance_total': weekly_attendance_total,
        'present_today': present_today,
        'absent_today': absent_today,
        'clock_in_rate': clock_in_rate,
        'punctuality_rate': punctuality_rate,
    }

    # --- Teacher Attendance Rate ---
    teacher_present = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        was_present=True
    ).count()
    teacher_absent = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        was_present=False
    ).count()
    teacher_total = teacher_present + teacher_absent
    teacher_attendance_rate = {
        'present_pct': round((teacher_present / teacher_total) * 100, 1) if teacher_total else 0,
        'absent_pct': round((teacher_absent / teacher_total) * 100, 1) if teacher_total else 0,
    }

    # --- Student Attendance Rate ---
    total_student_present = StudentAttendance.objects.filter(
        class_id__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        was_present=True
    ).count()
    total_student_absent = StudentAttendance.objects.filter(
        class_id__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        was_present=False
    ).count()
    total_student = total_student_present + total_student_absent
    student_regularity = round((total_student_present / total_student) * 100, 1) if total_student else 0

    total_present = teacher_present + total_student_present
    total_absent = teacher_absent + total_student_absent
    total_records = total_present + total_absent
    school_attendance_rate = round((total_present / total_records) * 100, 1) if total_records else 0

    # --- Terminal Teacher Attendance ---
    terminal_teacher_attendance = []
    for entry in teacher_attendance_counts:
        full_name = f"{entry['teacher__user__first_name']} {entry['teacher__user__last_name']}"
        total_days_for_teacher = entry['present_days'] + entry['absent_days']
        rate = round((entry['present_days'] / total_days_for_teacher) * 100, 1) if total_days_for_teacher else 0
        if rate >= 95:
            status = "Excellent"
        elif rate >= 90:
            status = "Very Good"
        elif rate >= 85:
            status = "Good"
        elif rate >= 75:
            status = "Satisfactory"
        else:
            status = "Bad"
        terminal_teacher_attendance.append({
            'name': full_name,
            'present_days': entry['present_days'],
            'absent_days': entry['absent_days'],
            'attendance_rate': rate,
            'status': status
        })

    # --- Student Attendance Chart ---
    student_attendance_chart = []
    for c in ClassGroup.objects.filter(school=school):
        present_count = StudentAttendance.objects.filter(
            class_id=c,
            academic_year=selected_academic_year,
            term=selected_term,
            was_present=True
        ).count()
        absent_count = StudentAttendance.objects.filter(
            class_id=c,
            academic_year=selected_academic_year,
            term=selected_term,
            was_present=False
        ).count()
        student_attendance_chart.append({
            "class": c.name,
            "present": present_count,
            "absent": absent_count
        })

    # --- Weekly Attendance Table ---
    weekly_attendance_table = []
    classes = list(ClassGroup.objects.filter(school=school))
    for week in academic_weeks:
        if week['start'] <= today:
            row = {"week": f"Week {week['number']}"}
            for c in classes:
                week_end = min(week['end'], today)
                week_present = StudentAttendance.objects.filter(
                    class_id=c,
                    academic_year=selected_academic_year,
                    term=selected_term,
                    date__range=(week['start'], week_end),
                    was_present=True
                ).count()
                week_absent = StudentAttendance.objects.filter(
                    class_id=c,
                    academic_year=selected_academic_year,
                    term=selected_term,
                    date__range=(week['start'], week_end),
                    was_present=False
                ).count()
                total = week_present + week_absent
                row[c.name] = round((week_present / total) * 100, 1) if total else 0
            weekly_attendance_table.append(row)

    # --- Teacher Punctuality Chart ---
    teacher_punctuality_chart = []
    today_date = localdate()
    buckets = [
        ("6:00-7:00", time(6, 0), time(7, 0)),
        ("7:01-7:30", time(7, 1), time(7, 30)),
        ("7:31-8:00", time(7, 31), time(8, 0)),
        ("8:01-9:00", time(8, 1), time(9, 0)),
        ("9:01-15:00", time(9, 1), time(15, 0)),
    ]
    for label, start_time, end_time in buckets:
        start_dt = datetime.combine(today_date, start_time)
        end_dt = datetime.combine(today_date, end_time)

        male_total = TeacherAttendance.objects.filter(
            teacher__school=school,
            academic_year=selected_academic_year,
            term=selected_term,
            teacher__user__sex="male"
        ).count()
        female_total = TeacherAttendance.objects.filter(
            teacher__school=school,
            academic_year=selected_academic_year,
            term=selected_term,
            teacher__user__sex="female"
        ).count()

        male_in_bucket = TeacherAttendance.objects.filter(
            teacher__school=school,
            academic_year=selected_academic_year,
            term=selected_term,
            teacher__user__sex="male",
            check_in_time__gte=start_dt,
            check_in_time__lt=end_dt
        ).count()
        female_in_bucket = TeacherAttendance.objects.filter(
            teacher__school=school,
            academic_year=selected_academic_year,
            term=selected_term,
            teacher__user__sex="female",
            check_in_time__gte=start_dt,
            check_in_time__lt=end_dt
        ).count()

        teacher_punctuality_chart.append({
            "bucket": label,
            "male_pct": round((male_in_bucket / male_total) * 100, 1) if male_total else 0,
            "female_pct": round((female_in_bucket / female_total) * 100, 1) if female_total else 0,
        })

    # --- Recent Absences ---
    recent_absences = (
        StudentAttendance.objects.filter(
            class_id__school=school,
            academic_year=selected_academic_year,
            term=selected_term,
            was_present=False
        )
        .values("student__first_name", "student__last_name", "class_id__name")
        .annotate(absent_count=Count("id"))
        .order_by("-absent_count", "student__first_name")[:10]
    )

    # --- Next Event & Holiday ---
    next_event = term_config.events.filter(date__gte=today).order_by("date").first()
    next_holiday = term_config.holidays.filter(date__gte=today).order_by("date").first()

    # --- Pending Approvals ---
    pending_approvals = TeacherAttendance.objects.filter(
        teacher__school=school,
        academic_year=selected_academic_year,
        term=selected_term,
        confirmed_by_headteacher=None
    ).count()

    # --- Context ---
    context = {
        'academic_years': available_years,
        'terms': available_terms,
        'selected_academic_year': selected_academic_year,
        'selected_term': selected_term,
        'academic_weeks': academic_weeks,
        'teacher_attendance_counts': teacher_attendance_counts,
        'donut_data': donut_data,
        'attendance_cards': attendance_cards,
        'teacher_attendance_rate': teacher_attendance_rate,
        'student_regularity': student_regularity,
        'school_attendance_rate': school_attendance_rate,
        'terminal_teacher_attendance': terminal_teacher_attendance,
        'student_attendance_chart': student_attendance_chart,
        'weekly_attendance_table': weekly_attendance_table,
        'teacher_punctuality_chart': teacher_punctuality_chart,
        'recent_absences': recent_absences,
        'next_event': next_event,
        'next_holiday': next_holiday,
        'pending_approvals': pending_approvals,
        'term_config': term_config,
    }

    if request.GET.get('format') == 'json':
        json_data = {
            **context,
            'recent_absences': list(recent_absences),
            'teacher_attendance_counts': list(teacher_attendance_counts),
            'academic_weeks': [{
                'number': week['number'],
                'start': week['start'].isoformat(),
                'end': week['end'].isoformat(),
                'label': week['label']
            } for week in academic_weeks],
            'next_event': {
                'name': next_event.description if next_event else '',
                'date': next_event.date.isoformat() if next_event else '',
                'description': next_event.description if next_event else ''
            },
            'next_holiday': {
                'name': next_holiday.name if next_holiday else '',
                'date': next_holiday.date.isoformat() if next_holiday else '',
                'description': next_holiday.description if next_holiday else ''
            }
        }
        return JsonResponse(json_data)

    return render(request, 'school/attendance_dashboard.html', context)



@login_required
def term_config_view(request):
    user = request.user

    if not hasattr(user, "school"):
        return redirect("homepage")
    school = user.school

    # Get available academic years and terms
    filter_options = json.loads(get_available_terms(request).content)
    available_years = [
        year["name"] for year in filter_options.get("academic_years", [])
    ]
    available_terms = [term["name"] for term in filter_options.get("terms", [])]

    academic_year = request.GET.get("academic_year")
    selected_academic_year = (
        academic_year
        if academic_year in available_years
        else filter_options.get("selected_academic_year")
    )

    term = request.GET.get("term")
    selected_term = (
        term if term in available_terms else filter_options.get("selected_term", "Term 1")
    )

    term_config = TermConfig.objects.filter(
        school=school, academic_year=selected_academic_year, term=selected_term
    ).first()

    if request.method == "POST":
        start_date_str = request.POST.get("start_date")
        end_date_str = request.POST.get("end_date")

        try:
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()

            if start_date > end_date:
                messages.error(request, "Start date must be before end date.")
            else:
                if term_config:
                    term_config.start_date = start_date
                    term_config.end_date = end_date
                    term_config.save()
                    messages.success(request, "Term dates updated successfully.")
                else:
                    TermConfig.objects.create(
                        school=school,
                        academic_year=selected_academic_year,
                        term=selected_term,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    messages.success(request, "Term created successfully.")

                term_config = TermConfig.objects.filter(
                    school=school,
                    academic_year=selected_academic_year,
                    term=selected_term,
                ).first()
        except (ValueError, TypeError):
            messages.error(request, "Invalid date format. Please use YYYY-MM-DD.")

    context = {
        "academic_years": available_years,
        "terms": available_terms,
        "selected_academic_year": selected_academic_year,
        "selected_term": selected_term,
        "term_config": term_config,
    }
    return render(request, "school/term_config.html", context)


@require_POST
@login_required
def add_holiday(request, termconfig_id):
    termconfig = get_object_or_404(TermConfig, id=termconfig_id, school=request.user.school)
    date = request.POST.get("date")
    description = request.POST.get("description", "").strip()

    try:
        holiday = Holiday(termconfig=termconfig, date=date, description=description, is_national=False)
        holiday.full_clean()
        holiday.save()
        return JsonResponse({
            "status": "ok",
            "holiday": {
                "id": holiday.id,
                "date": holiday.date.isoformat(),
                "description": holiday.description or "",
                "is_national": holiday.is_national,
            }
        })
    except (ValidationError, IntegrityError) as e:
        return JsonResponse({"status": "error", "errors": str(e)}, status=400)


@require_POST
@login_required
def add_event(request, termconfig_id):
    termconfig = get_object_or_404(TermConfig, id=termconfig_id, school=request.user.school)
    date = request.POST.get("date")
    description = request.POST.get("description", "").strip()

    try:
        event = Event(termconfig=termconfig, date=date, description=description)
        event.full_clean()
        event.save()
        return JsonResponse({
            "status": "ok",
            "event": {
                "id": event.id,
                "date": event.date.isoformat(),
                "description": event.description,
            }
        })
    except (ValidationError, IntegrityError) as e:
        return JsonResponse({"status": "error", "errors": str(e)}, status=400)


@require_POST
@login_required
def delete_holiday(request, holiday_id):
    holiday = get_object_or_404(Holiday, id=holiday_id, termconfig__school=request.user.school)

    if holiday.is_national:
        return JsonResponse({"status": "error", "errors": "Cannot delete national holiday."}, status=403)

    holiday.delete()
    return JsonResponse({"status": "ok", "deleted_id": holiday_id})


@require_POST
@login_required
def delete_event(request, event_id):
    event = get_object_or_404(Event, id=event_id, termconfig__school=request.user.school)
    event.delete()
    return JsonResponse({"status": "ok", "deleted_id": event_id})
