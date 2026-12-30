import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as intakeClient from '../../api/intakeClient.ts'
import { CitizenAssistant } from './CitizenAssistant.tsx'

vi.mock('leaflet', () => {
  const mapInstance = {
    setView: () => mapInstance,
    flyTo: () => mapInstance,
    once: () => mapInstance,
    off: () => mapInstance,
    on: () => mapInstance,
    panTo: () => mapInstance,
    getZoom: () => 15,
    remove: () => {},
  }
  return {
    default: {
      map: () => mapInstance,
      tileLayer: () => ({ addTo: () => ({}) }),
      marker: () => ({ addTo: () => ({ setLatLng: () => ({}) }), on: () => ({}), remove: () => {} }),
      divIcon: () => ({}),
    },
  }
})

describe('CitizenAssistant Phase 2 Smart Site Location Flow', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.spyOn(intakeClient, 'fetchCategories').mockResolvedValue([])
    vi.spyOn(intakeClient, 'autoTriageComplaint').mockResolvedValue({
      auto_filled: false,
      title: null,
      category_id: null,
      category: null,
      subcategory: null,
      department_code: null,
      department_name: null,
      priority: null,
      confidence: 0,
      needs_manual_input: true,
      fallback_reason: 'low_confidence',
    })
    vi.spyOn(intakeClient, 'createTextIntakeDraft').mockResolvedValue({
      draft_id: 'draft-loc',
      status: 'ACTIVE',
      turn_count: 1,
      candidate_category_id: null,
      candidate_category_name: null,
      candidate_subcategory: null,
      candidate_department_name: null,
      candidate_requires_human_review: null,
      title: null,
      complaint_text: null,
      original_text: 'Main road has water leakage',
      transcript_text: null,
      detected_language: 'en',
      language_confidence: 0.9,
      language_uncertainty_reason: null,
      citizen_confirmed_language: null,
      broad_location_taluka: null,
      broad_location_locality: null,
      location_district: null,
      location_state: null,
      location_uncertainty_note: null,
      suggested_urgency: null,
      urgency_evidence: null,
      extraction_confidence: null,
      missing_details: [],
      clarification_questions: [],
      uncertainties: [],
      ready_for_confirmation: false,
      submitted_grievance_id: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      confirmed_at: null,
      turns: [],
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function goToStep2() {
    render(
      <CitizenAssistant
        token="tok"
        userEmail="cit-p2@test.local"
        userName="Citizen"
        lang="en"
        grievances={[]}
        onSubmitted={() => {}}
        onOpen={() => {}}
      />,
    )
    fireEvent.change(screen.getByLabelText('Describe the problem, or tap the mic and speak'), {
      target: { value: 'Main road has heavy water pipe leakage near bus stand.' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Submit for analysis' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    expect(screen.getByText('Are you currently at the location where this incident happened?')).toBeInTheDocument()
  }

  it('does not request geolocation before explicit consent, and captures GPS_AUTO + reverse geocode on Yes', async () => {
    const getCurrentPosition = vi.fn((success: PositionCallback) => {
      success({
        coords: {
          latitude: 19.1383,
          longitude: 77.321,
          accuracy: 14.2,
          altitude: null,
          altitudeAccuracy: null,
          heading: null,
          speed: null,
        },
        timestamp: Date.now(),
      } as GeolocationPosition)
    })
    vi.stubGlobal('navigator', {
      ...navigator,
      geolocation: { getCurrentPosition },
    })
    const fetchSpy = vi.fn()
    vi.stubGlobal('fetch', fetchSpy)
    const reverseSpy = vi
      .spyOn(intakeClient, 'reverseGeocodeCoordinates')
      .mockResolvedValue({
        display_name: 'Station Road, Shivajinagar, Nanded',
        place: '',
        street: 'Station Road',
        block: '',
        locality: 'Shivajinagar',
        taluka: 'Nanded',
        city: 'Nanded',
        district: 'Nanded',
        state: 'Maharashtra',
        postcode: '431602',
        country: 'India',
        attribution: '© OpenStreetMap contributors',
        cached: false,
      })

    await goToStep2()
    expect(getCurrentPosition).not.toHaveBeenCalled()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: "Yes, I'm at the location" }))
      await Promise.resolve()
    })

    expect(getCurrentPosition).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect(screen.getByRole('region', { name: 'GPS coordinates captured' })).toHaveTextContent(
        '19.13830, 77.32100',
      )
    })
    expect(reverseSpy).toHaveBeenCalledWith(
      'tok',
      19.1383,
      77.321,
      expect.any(AbortSignal),
    )
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(screen.getByRole('region', { name: 'GPS coordinates captured' })).toHaveTextContent(
      '±14.2 m',
    )
    expect(screen.getByRole('region', { name: 'GPS coordinates captured' })).toHaveTextContent(
      'Station Road, Shivajinagar, Nanded',
    )
    expect(screen.getByRole('region', { name: 'GPS coordinates captured' })).toHaveTextContent(
      '© OpenStreetMap contributors',
    )

    // Manual override clears coordinates
    fireEvent.click(screen.getByRole('button', { name: 'Enter manually instead' }))
    expect(screen.queryByRole('region', { name: 'GPS coordinates captured' })).not.toBeInTheDocument()
  })

  it('retains GPS coordinates when reverse geocoding fails', async () => {
    vi.stubGlobal('navigator', {
      ...navigator,
      geolocation: {
        getCurrentPosition: (success: PositionCallback) => {
          success({
            coords: { latitude: 19.15, longitude: 77.31, accuracy: 20 } as GeolocationCoordinates,
            timestamp: Date.now(),
          } as GeolocationPosition)
        },
      },
    })
    vi.spyOn(intakeClient, 'reverseGeocodeCoordinates').mockRejectedValue(
      new Error('Reverse geocode proxy down'),
    )

    await goToStep2()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: "Yes, I'm at the location" }))
      await Promise.resolve()
    })

    const card = await screen.findByRole('region', { name: 'GPS coordinates captured' })
    expect(card).toHaveTextContent('19.15000, 77.31000')
    expect(card).toHaveTextContent('±20 m')
  })

  it.each([
    [1, 'Location permission was denied'],
    [2, 'Location is currently unavailable'],
    [3, 'Location request timed out'],
  ])('handles GPS error code %i gracefully with manual fallback and Retry GPS', async (code, expectedMsg) => {
    vi.stubGlobal('navigator', {
      ...navigator,
      geolocation: {
        getCurrentPosition: (_s: PositionCallback, error: PositionErrorCallback) => {
          error({ code, message: 'err', PERMISSION_DENIED: 1, POSITION_UNAVAILABLE: 2, TIMEOUT: 3 } as GeolocationPositionError)
        },
      },
    })

    await goToStep2()
    fireEvent.click(screen.getByRole('button', { name: "Yes, I'm at the location" }))

    expect(screen.getByRole('alert')).toHaveTextContent(expectedMsg)
    expect(screen.getByRole('button', { name: 'Retry GPS' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'GPS coordinates captured' })).not.toBeInTheDocument()
  })

  it('falls back cleanly when browser geolocation is unsupported or citizen chooses No', async () => {
    vi.stubGlobal('navigator', { ...navigator, geolocation: undefined })
    await goToStep2()

    fireEvent.click(screen.getByRole('button', { name: "No, I'm somewhere else" }))
    expect(screen.queryByRole('region', { name: 'GPS coordinates captured' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: "Yes, I'm at the location" }))
    expect(screen.getByRole('alert')).toHaveTextContent('does not support GPS geolocation')
  })
})
