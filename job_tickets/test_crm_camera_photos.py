import io
from decimal import Decimal
from django.test import TestCase, Client as TestClient
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from job_tickets.models import (
    CompanyWorkspace,
    CompanyProfile,
    CompanyUserMembership,
    SalesLead,
    LeadCameraAnglePhoto,
    LeadActivityLog,
    get_or_create_default_crm_categories,
    get_or_create_default_crm_stages,
)


class CRMCameraAnglePhotoTests(TestCase):
    def setUp(self):
        self.client = TestClient()

        self.user = User.objects.create_user(
            username="cctv_admin",
            password="password123",
            is_staff=True,
            is_superuser=True,
        )

        self.workspace = CompanyWorkspace.objects.create(
            name="Alpha Security Systems",
            slug="alpha-sec",
            status=CompanyWorkspace.STATUS_ACTIVE,
            owner=self.user,
        )

        self.company = CompanyProfile.get_profile(workspace=self.workspace)

        CompanyUserMembership.objects.create(
            workspace=self.workspace,
            user=self.user,
            role=CompanyUserMembership.ROLE_ADMIN,
            is_active=True,
        )

        get_or_create_default_crm_categories(self.company)
        get_or_create_default_crm_stages(self.company)

        # 1. CCTV Lead
        self.cctv_lead = SalesLead.objects.create(
            company=self.company,
            title="8 Camera Villa Installation",
            category="cctv",
            customer_name="Mr. Ashraf",
            customer_phone="9876543210",
            stage="requirements",
            deal_value=Decimal("45000.00"),
            created_by=self.user,
            assigned_to=self.user,
        )

        # 2. Non-CCTV Lead (Custom PC)
        self.pc_lead = SalesLead.objects.create(
            company=self.company,
            title="Gaming PC Setup",
            category="custom_pc",
            customer_name="Mr. Rahul",
            customer_phone="9876500000",
            stage="new",
            deal_value=Decimal("85000.00"),
            created_by=self.user,
            assigned_to=self.user,
        )

        self.client.login(username="cctv_admin", password="password123")

    def _dummy_image(self, name="angle_gate.jpg", content=b"\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xFF\xDB\x00C\x00"):
        return SimpleUploadedFile(name, content, content_type="image/jpeg")

    def test_model_creation_and_properties(self):
        """Test LeadCameraAnglePhoto model fields, __str__, and photo_url property."""
        img = self._dummy_image()
        photo = LeadCameraAnglePhoto.objects.create(
            lead=self.cctv_lead,
            camera_label="Camera 1: Main Gate",
            coverage_notes="Covers the driveway and gate entrance with 2.8mm wide angle lens.",
            image=img,
            image_name=img.name,
            image_content_type="image/jpeg",
            image_data=img.read(),
            uploaded_by=self.user,
        )

        self.assertIn("Camera 1: Main Gate", str(photo))
        self.assertTrue(photo.photo_url)
        self.assertIn(f"/staff/crm/lead/{self.cctv_lead.id}/camera-photos/{photo.id}/file/", photo.photo_url)

    def test_upload_api_restricted_to_cctv(self):
        """Verify that uploading camera angle photo to a non-CCTV lead is strictly rejected."""
        img = self._dummy_image()
        url = reverse("crm_lead_camera_photo_upload_api", args=[self.pc_lead.id])
        response = self.client.post(url, {
            "camera_label": "Front View",
            "image_file": img,
        })
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertFalse(data["success"])
        self.assertIn("strictly for CCTV", data["error"])

    def test_upload_api_success(self):
        """Test uploading a camera angle photo to a CCTV lead via AJAX endpoint."""
        img = self._dummy_image()
        url = reverse("crm_lead_camera_photo_upload_api", args=[self.cctv_lead.id])
        response = self.client.post(url, {
            "camera_label": "Camera 2: Cash Counter",
            "coverage_notes": "Focused 4mm lens directly facing the cash drawer.",
            "image_file": img,
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["photo"]["camera_label"], "Camera 2: Cash Counter")

        # Verify DB entry
        photo = LeadCameraAnglePhoto.objects.get(id=data["photo"]["id"])
        self.assertEqual(photo.lead, self.cctv_lead)
        self.assertEqual(photo.camera_label, "Camera 2: Cash Counter")
        self.assertIsNotNone(photo.image_data)

        # Verify activity log
        log = LeadActivityLog.objects.filter(lead=self.cctv_lead, action_type="camera_photo_added").first()
        self.assertIsNotNone(log)
        self.assertIn("Camera 2: Cash Counter", log.note)

    def test_stream_camera_photo_file(self):
        """Test file serving endpoint for both image_data and image file fallback."""
        img_bytes = b"\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00TESTIMAGEBYTES"
        img = self._dummy_image(content=img_bytes)
        photo = LeadCameraAnglePhoto.objects.create(
            lead=self.cctv_lead,
            camera_label="Camera 3: Rear Porch",
            image_name="rear_porch.jpg",
            image_content_type="image/jpeg",
            image_data=img_bytes,
            uploaded_by=self.user,
        )

        url = reverse("crm_lead_camera_photo_file", args=[self.cctv_lead.id, photo.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response.content, img_bytes)

    def test_delete_camera_photo_api(self):
        """Test deleting a camera angle photo via AJAX endpoint."""
        img = self._dummy_image()
        photo = LeadCameraAnglePhoto.objects.create(
            lead=self.cctv_lead,
            camera_label="Camera 4: Boundary Wall",
            image_name="boundary.jpg",
            image_content_type="image/jpeg",
            image_data=b"sample",
            uploaded_by=self.user,
        )

        url = reverse("crm_lead_camera_photo_delete_api", args=[self.cctv_lead.id, photo.id])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])

        # Verify deleted from DB
        self.assertFalse(LeadCameraAnglePhoto.objects.filter(id=photo.id).exists())

        # Verify activity log
        log = LeadActivityLog.objects.filter(lead=self.cctv_lead, action_type="camera_photo_deleted").first()
        self.assertIsNotNone(log)
        self.assertIn("Camera 4: Boundary Wall", log.note)

    def test_lead_detail_ui_category_conditional_rendering(self):
        """Verify that camera angles card is only rendered for CCTV category in lead_detail.html."""
        # 1. CCTV Lead detail page
        cctv_url = reverse("crm_lead_detail", args=[self.cctv_lead.id])
        cctv_resp = self.client.get(cctv_url)
        self.assertEqual(cctv_resp.status_code, 200)
        self.assertContains(cctv_resp, "Camera Angles & Site Survey Coverage")
        self.assertContains(cctv_resp, "id=\"addCameraAngleModal\"")

        # 2. Non-CCTV Lead detail page
        pc_url = reverse("crm_lead_detail", args=[self.pc_lead.id])
        pc_resp = self.client.get(pc_url)
        self.assertEqual(pc_resp.status_code, 200)
        self.assertNotContains(pc_resp, "Camera Angles & Site Survey Coverage")
        self.assertNotContains(pc_resp, "id=\"addCameraAngleModal\"")

    def test_lead_create_with_camera_photos(self):
        """Test creating a new CCTV lead with initial camera angle photos attached."""
        create_url = reverse("crm_lead_create")
        img1 = self._dummy_image("cam1.jpg", b"photo_bytes_1")
        img2 = self._dummy_image("cam2.jpg", b"photo_bytes_2")

        post_data = {
            "category": "cctv",
            "title": "Shop 4 Camera Setup",
            "customer_name": "Suresh Kumar",
            "customer_phone": "9847112233",
            "deal_value": "32000.00",
            "stage": "new",
            "camera_angle_labels": ["Camera 1: Entrance", "Camera 2: Billing"],
            "camera_angle_notes": ["2.8mm dome", "4mm bullet"],
            "camera_angle_photos": [img1, img2],
        }

        response = self.client.post(create_url, post_data)
        self.assertEqual(response.status_code, 302)

        created_lead = SalesLead.objects.filter(customer_phone="9847112233").first()
        self.assertIsNotNone(created_lead)
        self.assertEqual(created_lead.category, "cctv")

        # Check camera photos created
        photos = list(created_lead.camera_photos.order_by("id"))
        self.assertEqual(len(photos), 2)
        self.assertEqual(photos[0].camera_label, "Camera 1: Entrance")
        self.assertEqual(photos[0].coverage_notes, "2.8mm dome")
        self.assertEqual(photos[1].camera_label, "Camera 2: Billing")
        self.assertEqual(photos[1].coverage_notes, "4mm bullet")

    def test_batch_camera_photos_upload_api(self):
        """Test multi-photo batch upload with custom labels and notes via AJAX endpoint."""
        img1 = self._dummy_image("cam_main_gate.jpg", b"batch_image_bytes_1")
        img2 = self._dummy_image("cam_parking.jpg", b"batch_image_bytes_2")
        img3 = self._dummy_image("cam_reception.jpg", b"batch_image_bytes_3")

        url = reverse("crm_lead_camera_photo_upload_api", args=[self.cctv_lead.id])
        post_data = {
            "image_files": [img1, img2, img3],
            "camera_labels": ["Camera 1: Main Gate", "Camera 2: Parking Lot", "Camera 3: Front Reception"],
            "coverage_notes": ["2.8mm wide angle, 12ft mount", "4mm bullet lens, night color", "3.6mm dome lens"],
        }

        response = self.client.post(url, post_data)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["photos"]), 3)

        # Check DB records
        photos = list(self.cctv_lead.camera_photos.order_by("id"))
        self.assertEqual(len(photos), 3)
        self.assertEqual(photos[0].camera_label, "Camera 1: Main Gate")
        self.assertEqual(photos[0].coverage_notes, "2.8mm wide angle, 12ft mount")
        self.assertEqual(photos[1].camera_label, "Camera 2: Parking Lot")
        self.assertEqual(photos[2].camera_label, "Camera 3: Front Reception")

        # Verify activity log
        log = LeadActivityLog.objects.filter(lead=self.cctv_lead, action_type="camera_photo_added").latest("id")
        self.assertIn("Added 3 CCTV camera angle photos", log.note)
        self.assertIn("Camera 1: Main Gate", log.note)

    def test_batch_camera_photos_upload_auto_labels(self):
        """Test batch upload auto-assigns sequential labels when labels list is omitted."""
        img1 = self._dummy_image("img_a.jpg", b"bytes_a")
        img2 = self._dummy_image("img_b.jpg", b"bytes_b")

        url = reverse("crm_lead_camera_photo_upload_api", args=[self.cctv_lead.id])
        post_data = {
            "image_files": [img1, img2],
        }

        response = self.client.post(url, post_data)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["count"], 2)

        photos = list(self.cctv_lead.camera_photos.order_by("id"))
        self.assertEqual(len(photos), 2)
        self.assertEqual(photos[0].camera_label, "Camera 1")
        self.assertEqual(photos[1].camera_label, "Camera 2")

    def test_batch_camera_photos_upload_empty_validation(self):
        """Test that submitting upload endpoint without files returns 400 error."""
        url = reverse("crm_lead_camera_photo_upload_api", args=[self.cctv_lead.id])
        response = self.client.post(url, {})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

