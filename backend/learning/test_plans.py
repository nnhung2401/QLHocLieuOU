from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TransactionTestCase

from .models import (
    LearningPlan,
    Level,
    Material,
    Notification,
    OnlineClass,
    PlanItem,
    Subject,
    Topic,
    User,
)


class PlanModelTests(TransactionTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user("plan_teacher", role=User.LECTURER)
        self.student = User.objects.create_user("plan_student", role=User.STUDENT)
        self.subject = Subject.objects.create(name="Toán rời rạc")
        self.topic = Topic.objects.create(name="Đồ thị", subject=self.subject)
        self.level = Level.objects.create(name="Cơ bản")
        self.material = Material.objects.create(
            owner=self.teacher,
            title="Giáo trình đồ thị",
            topic=self.topic,
            level=self.level,
            type="TEXTBOOK",
            access="OPEN",
            external_url="https://example.invalid/graph",
        )
        self.course = OnlineClass.objects.create(
            subject=self.subject, teacher=self.teacher, title="Lớp đồ thị", fee=0
        )

    def test_single_active_plan_validation(self):
        plan1 = LearningPlan.objects.create(student=self.student, active=True)
        plan2 = LearningPlan(student=self.student, active=True)
        with self.assertRaises(ValidationError):
            plan2.clean()
        plan1.active = False
        plan1.save(update_fields=["active"])
        plan2.clean()
        plan2.save()
        self.assertTrue(plan2.active)

    def test_plan_item_constraints(self):
        plan = LearningPlan.objects.create(student=self.student, active=True)
        PlanItem.objects.create(plan=plan, position=1, kind="MATERIAL", material=self.material)
        PlanItem.objects.create(plan=plan, position=2, kind="COURSE", course=self.course)
        PlanItem.objects.create(plan=plan, position=3, kind="EXERCISE", exercise_text="Làm bài 1")
        PlanItem.objects.create(plan=plan, position=4, kind="EXERCISE", exercise_text="Làm bài 2")

        # N06: Position trùng hoặc <= 0
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=1, kind="EXERCISE", exercise_text="Trùng vị trí")
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=0, kind="EXERCISE", exercise_text="Vị trí 0")

        # N07: Sai loại đích
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=5, kind="MATERIAL", course=self.course)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=6, kind="COURSE", material=self.material)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=7, kind="EXERCISE", material=self.material, exercise_text="Sai")
        with self.assertRaises(ValidationError):
            PlanItem(plan=plan, position=8, kind="EXERCISE", exercise_text="   ").clean()

        # N08: Trùng học liệu hoặc lớp trong cùng plan
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=9, kind="MATERIAL", material=self.material)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=10, kind="COURSE", course=self.course)

    def test_notification_constraints(self):
        plan1 = LearningPlan.objects.create(student=self.student, active=False)
        plan2 = LearningPlan.objects.create(student=self.student, active=True)
        Notification.objects.create(plan=plan1, milestone=25)
        Notification.objects.create(plan=plan2, milestone=25)
        with self.assertRaises(IntegrityError):
            Notification.objects.create(plan=plan2, milestone=25)
        for invalid in (0, 10, 30, 101):
            with self.assertRaises(IntegrityError):
                Notification.objects.create(plan=plan2, milestone=invalid)

    def test_migration_rollback_and_reapply_preserves_old_data(self):
        # Kiểm chứng rollback 0011 -> 0010 -> 0011 trên DB thử không làm mất dữ liệu nghiệp vụ cũ.
        old_material_id = self.material.pk
        old_course_id = self.course.pk
        call_command("migrate", "learning", "0010_consent", verbosity=0)
        self.assertTrue(Material.objects.filter(pk=old_material_id).exists())
        self.assertTrue(OnlineClass.objects.filter(pk=old_course_id).exists())
        call_command("migrate", "learning", "0011_learning_plan", verbosity=0)
        self.assertTrue(Material.objects.filter(pk=old_material_id).exists())
        self.assertTrue(OnlineClass.objects.filter(pk=old_course_id).exists())
        plan = LearningPlan.objects.create(student=self.student, active=True)
        self.assertEqual(LearningPlan.objects.filter(pk=plan.pk).count(), 1)
