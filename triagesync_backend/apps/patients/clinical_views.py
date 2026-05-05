from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status
from django.utils import timezone

from triagesync_backend.apps.authentication.permissions import IsStaffOrAdmin, IsAdmin
from .models import PatientSubmission
from .serializers import StaffNoteSerializer, VitalsLogSerializer
from triagesync_backend.apps.core.response import error_response, not_found_response
from triagesync_backend.apps.notifications.services.notification_service import NotificationService
from triagesync_backend.apps.realtime.services.broadcast_service import broadcast_queue_snapshot

class ClinicalVerificationView(APIView):
    """
    Digital signature for clinical triage verification.
    PATCH /api/v1/triage/{id}/verify/
    """
    permission_classes = [IsAuthenticated, IsStaffOrAdmin]

    def patch(self, request, submission_id):
        user = request.user
        if user.role not in ['doctor', 'nurse', 'admin']:
            return error_response(
                code="PERMISSION_DENIED",
                message="Only clinical staff can verify triage results.",
                status_code=status.HTTP_403_FORBIDDEN
            )
        
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            submission.verified_by_user = user
            submission.verified_at = timezone.now()
            submission.save()
            try:
                broadcast_queue_snapshot(submission.id)
            except Exception:
                pass
            NotificationService.create_notification(
                user=submission.patient.user,
                notification_type="triage_status_change",
                title="Triage Verified",
                message=f"Your triage case #{submission.id} has been verified by staff.",
                metadata={
                    "submission_id": submission.id,
                    "verified_by": user.id,
                    "action_type": "verification",
                },
            )
            
            return Response({
                "message": "Triage verified successfully",
                "verified_at": submission.verified_at,
                "verified_by": user.username
            }, status=status.HTTP_200_OK)
        except PatientSubmission.DoesNotExist:
            return not_found_response("Submission not found")


class StaffNoteView(APIView):
    """
    Internal staff notes and observations.
    POST /api/v1/triage/{id}/notes/
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, submission_id):
        # Staff can see all notes, patients only non-internal notes (if allowed)
        user = request.user
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            # If patient, verify they own the submission
            if user.role == 'patient' and submission.patient.user != user:
                return error_response(code="ACCESS_DENIED", status_code=403, message="Not your submission")
            
            notes = submission.notes.all()
            if user.role == 'patient':
                notes = notes.filter(is_internal=False)
            
            serializer = StaffNoteSerializer(notes, many=True)
            return Response(serializer.data)
        except PatientSubmission.DoesNotExist:
            return not_found_response()

    def post(self, request, submission_id):
        user = request.user
        if user.role not in ['doctor', 'nurse', 'admin']:
            return error_response(code="PERMISSION_DENIED", status_code=403, message="Staff only")
            
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            serializer = StaffNoteSerializer(data=request.data)
            if serializer.is_valid():
                serializer.save(submission=submission, author=user)
                try:
                    broadcast_queue_snapshot(submission.id)
                except Exception:
                    pass
                if not serializer.validated_data.get("is_internal", True):
                    NotificationService.create_notification(
                        user=submission.patient.user,
                        notification_type="system_message",
                        title="New Update From Staff",
                        message=f"A new update was added to your triage case #{submission.id}.",
                        metadata={
                            "submission_id": submission.id,
                            "action_type": "staff_note",
                        },
                    )
                return Response(serializer.data, status=status.HTTP_201_CREATED)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        except PatientSubmission.DoesNotExist:
            return not_found_response()


class StaffAssignmentView(APIView):
    """
    Assign staff member to a triage record.
    PATCH /api/v1/triage/{id}/assign/
    """
    permission_classes = [IsAuthenticated, IsStaffOrAdmin]

    def patch(self, request, submission_id):
        user = request.user
        if user.role not in ['doctor', 'nurse', 'admin']:
            return error_response(code="PERMISSION_DENIED", status_code=403, message="Staff only")
            
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            submission.assigned_to = user
            submission.status = PatientSubmission.Status.IN_PROGRESS
            submission.save()
            try:
                broadcast_queue_snapshot(submission.id)
            except Exception:
                pass
            NotificationService.create_notification(
                user=submission.patient.user,
                notification_type="triage_status_change",
                title="Staff Assigned",
                message=f"Medical staff has been assigned to your triage case #{submission.id}.",
                metadata={
                    "submission_id": submission.id,
                    "assigned_to": user.id,
                    "action_type": "staff_assignment",
                },
            )
            
            return Response({
                "message": f"Assigned to {user.username}",
                "status": submission.status
            })
        except PatientSubmission.DoesNotExist:
            return not_found_response()


class VitalsHistoryView(APIView):
    """
    Historical vitals chronology.
    GET /api/v1/triage/{id}/vitals/history/
    POST /api/v1/triage/{id}/vitals/
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, submission_id):
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            # Verify ownership if patient
            if request.user.role == 'patient' and submission.patient.user != request.user:
                return error_response(code="ACCESS_DENIED", status_code=403, message="Forbidden")
                
            vitals = submission.vitals_history.all()
            serializer = VitalsLogSerializer(vitals, many=True)
            return Response(serializer.data)
        except PatientSubmission.DoesNotExist:
            return not_found_response()

    def post(self, request, submission_id):
        if request.user.role not in ['doctor', 'nurse', 'admin']:
            return error_response(code="PERMISSION_DENIED", status_code=403, message="Staff only")
            
        try:
            submission = PatientSubmission.objects.get(id=submission_id)
            serializer = VitalsLogSerializer(data=request.data)
            if serializer.is_valid():
                serializer.save(submission=submission, recorded_by=request.user)
                try:
                    broadcast_queue_snapshot(submission.id)
                except Exception:
                    pass
                NotificationService.create_notification(
                    user=submission.patient.user,
                    notification_type="system_message",
                    title="Vitals Updated",
                    message=f"A staff member updated vitals for your triage case #{submission.id}.",
                    metadata={
                        "submission_id": submission.id,
                        "action_type": "vitals_update",
                    },
                )
                return Response(serializer.data, status=status.HTTP_201_CREATED)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        except PatientSubmission.DoesNotExist:
            return not_found_response()
