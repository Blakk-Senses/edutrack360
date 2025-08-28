from django.urls import path
from core.views.view_teacher import (
    subject_performance_analysis, settings, get_classes_by_department,
    get_available_terms, get_departments, get_subjects_by_department,
    manual_upload_result, bulk_upload_results, download_result_template,
    get_classes, get_class_department, download_subject_analysis_pdf,
    class_performance_analysis, download_class_performance_pdf,
    upload_results, view_uploaded_files,delete_result_entry, delete_result_file, 
    view_result_entries,mark_attendance, get_students_by_class, student_attendance_summary,
    manual_upload_student, student_registration, bulk_upload_students,
    download_student_template, class_performance_api, get_class_students,
    generate_student_report
    
)

app_name = 'teacher'

urlpatterns =[
    path('departments/', get_departments, name='get_departments'),
    path('departments/<int:department_id>/classes/', get_classes_by_department, name='get_classes_by_department'),
    path('departments/<int:department_id>/subjects/', get_subjects_by_department, name='get_subjects_by_department'),
    path('available-terms/', get_available_terms, name='get_available_terms'),
    path('classes/', get_classes, name='get_classes'),
    path('students/<int:class_id>/', get_class_students, name='get_class_students'),
    path('classes/<int:class_group_id>/department/', get_class_department, name='get_class_department'),


    path('upload-results/', upload_results, name='upload_results'),
    path('upload-result/manual/', manual_upload_result, name='manual_upload'),
    path('upload-result/bulk/', bulk_upload_results, name='bulk_upload'),
    path(
    'upload-result/template/<int:class_id>/<int:subject_id>/<str:academic_year>/<str:term>/',
    download_result_template,
    name='download_result_template'
),


    path('settings/', settings, name='settings'),
    
    path("subject-performance-analysis/", subject_performance_analysis, name="subject_performance_analysis"),
    path("subject-performance/download/", download_subject_analysis_pdf, name="download_subject_analysis_pdf"),
    
    
    path("class-performance/analysis/", class_performance_analysis, name="class_performance_analysis"),
    path('class-performance/api/', class_performance_api, name='class_performance_api'),
    path("class-performance/download/", download_class_performance_pdf, name="download_class_performance_pdf"),

    path("files/", view_uploaded_files, name="view_uploaded_files"),
    path("files/<str:year>/<slug:term>/<int:subject_id>/<int:class_id>/delete/", delete_result_file, name="delete_result_file"),
    path("entry/<int:result_id>/delete/", delete_result_entry, name="delete_result_entry"),
    path("files/<slug:year>/<slug:term>/<int:subject_id>/<int:class_id>/view/", view_result_entries, name="view_result_entries"),

    path("generate-student-report/", generate_student_report, name="generate_student_report"),

    path("mark-attendance/", mark_attendance, name="mark_attendance"),
    path("attendance-summary/", student_attendance_summary, name="student_attendance_summary"),
    path("students/<int:class_id>/", get_students_by_class, name="get_students_by_class"),

    path('students/register/', student_registration, name='student_registration'),
    path('students/upload/manual/', manual_upload_student, name='manual_upload_student'),
    path('students/upload/bulk/', bulk_upload_students, name='bulk_upload_students'),
    path('students/template/<str:file_format>/<str:academic_year>/<str:class_id>/', download_student_template, name='download_student_template'),
]
