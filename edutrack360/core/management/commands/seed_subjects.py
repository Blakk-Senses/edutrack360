from django.core.management.base import BaseCommand
from core.models import Department, Subject

SUBJECTS_BY_DEPARTMENT = {
    "KG": [
        "Language & Literacy", "Numeracy", "Our World, Our People",
        "Creative Arts", "Physical Education", "Religious & Moral Education",
        "Ghanaian Language"
    ],
    "Lower Primary": [
        "English Language", "Ghanaian Language", "Mathematics",
        "Our World, Our People", "Religious & Moral Education",
        "Creative Arts", "Physical Education"
    ],
    "Upper Primary": [
        "English Language", "Ghanaian Language", "Mathematics",
        "Science", "Religious & Moral Education", "History",
        "Creative Arts", "Physical & Health Education", "Computing",
        "French", "Arabic"
    ],
    "JHS": [
        "English Language", "Ghanaian Language", "Mathematics",
        "Science", "Religious & Moral Education", "Creative Arts & Design",
        "Career Technology", "Social Studies", "Computing",
        "Physical & Health Education", "French", "Arabic"
    ]
}

class Command(BaseCommand):

    def handle(self, *args, **kwargs):
        self.stdout.write("Starting department and subject seeding...")

        for dept_name, subject_list in SUBJECTS_BY_DEPARTMENT.items():
            department, created = Department.objects.get_or_create(name=dept_name)
            dept_status = "Created" if created else "Exists"
            self.stdout.write(f"{dept_status} department: {dept_name}")

            for subject_name in subject_list:
                subject, _ = Subject.objects.get_or_create(name=subject_name)
                subject.department.add(department)
                self.stdout.write(f"   ↪ Linked subject: {subject_name}")

        self.stdout.write(self.style.SUCCESS("Departments and Subjects seeded successfully."))
