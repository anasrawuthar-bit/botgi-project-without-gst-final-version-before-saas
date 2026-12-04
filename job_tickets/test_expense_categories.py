from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import Expense, ExpenseCategory

User = get_user_model()


class ExpenseCategoryCRUDTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='exp_admin',
            password='pw',
            is_staff=True,
            is_superuser=True,
        )
        self.client = Client()
        self.client.force_login(self.staff)

    def test_expense_category_crud_and_safe_delete(self):
        # Dashboard seeds defaults and renders 200
        dash = self.client.get(reverse('expense_dashboard'), HTTP_HOST='localhost')
        self.assertEqual(dash.status_code, 200)
        self.assertTrue(ExpenseCategory.objects.exists())

        # Create custom category
        c_resp = self.client.post(
            reverse('expense_category_create'),
            data={'name': 'Courier & Logistics', 'display_order': '1'},
            HTTP_HOST='localhost',
        )
        self.assertEqual(c_resp.status_code, 302)
        cat = ExpenseCategory.objects.get(name='Courier & Logistics')
        self.assertTrue(cat.is_active)

        # Update category name
        u_resp = self.client.post(
            reverse('expense_category_update', args=[cat.id]),
            data={'name': 'Courier & Shipping', 'display_order': '2', 'is_active': 'on'},
            HTTP_HOST='localhost',
        )
        self.assertEqual(u_resp.status_code, 302)
        cat.refresh_from_db()
        self.assertEqual(cat.name, 'Courier & Shipping')
        self.assertEqual(cat.display_order, 2)

        # Create an expense using the custom category
        exp = Expense.objects.create(
            title='DTDC Parcel',
            amount='150.00',
            category=cat.code,
            recorded_by=self.staff,
        )
        self.assertEqual(exp.get_category_display(), 'Courier & Shipping')

        # Deleting an in-use category deactivates instead of hard-deleting
        d_resp = self.client.post(
            reverse('expense_category_delete', args=[cat.id]),
            HTTP_HOST='localhost',
        )
        self.assertEqual(d_resp.status_code, 302)
        cat.refresh_from_db()
        self.assertFalse(cat.is_active)

        # Create another unused category and hard-delete it
        self.client.post(
            reverse('expense_category_create'),
            data={'name': 'Temp Test Cat', 'display_order': '9'},
            HTTP_HOST='localhost',
        )
        temp_cat = ExpenseCategory.objects.get(name='Temp Test Cat')
        d2_resp = self.client.post(
            reverse('expense_category_delete', args=[temp_cat.id]),
            HTTP_HOST='localhost',
        )
        self.assertEqual(d2_resp.status_code, 302)
        self.assertFalse(ExpenseCategory.objects.filter(id=temp_cat.id).exists())
