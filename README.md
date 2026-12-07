# 🚧 AI-Based Road Hazard Reporting and Verification System

<p align="center">
  <strong>An Intelligent AI-Powered Platform for Safer Roads and Smarter Infrastructure Management</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Project-B.E.%20Final%20Year-blue" />
  <img src="https://img.shields.io/badge/Domain-AI%20%7C%20Computer%20Vision-green" />
  <img src="https://img.shields.io/badge/Status-In%20Development-orange" />
  <img src="https://img.shields.io/badge/Backend-FastAPI-009688" />
  <img src="https://img.shields.io/badge/Frontend-React-61DAFB" />
</p>

---

## 📌 About the Project

The **AI-Based Road Hazard Reporting and Verification System** is an intelligent web-based platform designed to improve road safety and infrastructure management by connecting citizens with government authorities.

Road hazards such as potholes, damaged roads, waterlogging, broken streetlights, damaged traffic signals and fallen utility poles can create serious safety risks.

Traditional reporting methods often involve manual complaints, delayed inspections and difficulties in verifying reported incidents.

Our proposed system addresses these challenges using Artificial Intelligence, Computer Vision, Image Similarity Detection, GPS Integration and Community-Based Verification.

Citizens can report road hazards by uploading photographs and sharing their geographical locations. The AI engine analyzes submitted images, identifies supported hazard categories, generates bounding boxes and confidence scores, and helps identify potentially duplicate reports.

Nearby citizens can participate in verifying reported incidents, while administrators and authorities can review, prioritize, assign and track hazards through dedicated dashboards.

The platform aims to make road hazard reporting more intelligent, transparent, efficient and accessible.

---

## 🎯 Project Objectives

- Develop a centralized platform for road hazard reporting.
- Implement AI-based road hazard detection and classification.
- Generate bounding boxes and confidence scores for detected hazards.
- Identify potentially duplicate reports using image similarity and geographical proximity.
- Enable community-based hazard verification.
- Calculate hazard severity and priority.
- Integrate GPS and interactive maps.
- Provide dedicated dashboards for administrators and authorities.
- Enable transparent report tracking and resolution.
- Generate analytical insights for infrastructure management.

---

## ✨ Key Features

### 1. User Authentication and Authorization
- Citizen registration and login.
- Administrator and authority login.
- JWT-based authentication.
- Role-Based Access Control (RBAC).
- Secure user management.

### 2. Road Hazard Reporting
- Upload road hazard photographs.
- Capture GPS coordinates.
- Manually select locations on a map.
- Select hazard categories.
- Add descriptions and submit reports.
- Track submitted reports.

### 3. AI-Based Hazard Detection
- Image preprocessing using OpenCV.
- Object detection using YOLO-based architecture.
- Hazard classification.
- Bounding box generation.
- Detection confidence scores.
- Structured AI detection results.

### 4. Duplicate Report Detection
- Perceptual image hashing (64-bit pHash).
- Image similarity comparison (with exact SHA-256 copy flagging).
- GPS-based geographical proximity.
- Potential duplicate identification.
- Duplicate review and linking.
- *Note: Default duplicate-scoring thresholds and weights (`50 m` radius, `90` days, `0.40 / 0.35 / 0.15 / 0.10`, threshold `0.75`) are untuned baseline values pending field dataset evaluation.*

### 5. Community-Based Verification
- View nearby reported hazards.
- Confirm genuine incidents.
- Dispute incorrect reports.
- Prevent repeated verification.
- Calculate community verification confidence.
- *Security note: Browser/client GPS coordinates are self-reported by the user agent and can be spoofed; server-side distance checks do not persist raw voter coordinates and are paired with account-age, duplicate-vote, and 24-hour rate limits as abuse controls.*

### 6. Hazard Severity and Priority
- Critical, High, Medium and Low classifications.
- AI confidence-based evaluation.
- Community verification consideration.
- Safety impact assessment.
- Configurable priority scoring.

### 7. Interactive Map and GPS Integration
- Interactive hazard map.
- Location-based reporting.
- Nearby hazard visualization.
- Category and severity filters.
- Geographical analysis.

### 8. Administrator and Authority Dashboard
- Monitor all reported hazards.
- Review AI detection results.
- Verify or reject reports.
- Assign incidents to authorities.
- Manage report statuses.
- Monitor resolved and pending incidents.

### 9. Report Status Tracking
- Submitted.
- Under Review.
- Verified.
- Assigned.
- In Progress.
- Resolved.
- Rejected.

### 10. Analytics and Reporting
- Total hazard reports.
- Category-wise statistics.
- Severity-wise statistics.
- Area-wise analysis.
- Pending versus resolved reports.
- Resolution performance.

---

## 🛠️ Technology Stack

### Backend
- Python
- FastAPI
- Uvicorn
- Pydantic
- SQLAlchemy
- Alembic

### Frontend
- React.js
- JavaScript / TypeScript
- Tailwind CSS
- React Router
- Axios

### Database
- PostgreSQL
- PostGIS

### Artificial Intelligence and Computer Vision
- Python
- OpenCV
- PyTorch
- YOLO-based Object Detection
- Perceptual Hashing
- Image Embeddings

### Maps and Geolocation
- Leaflet
- OpenStreetMap
- Browser Geolocation API

### Development Tools
- Google Antigravity
- Claude AI
- Git
- GitHub
- Docker (where required)

---

## 🏗️ System Architecture

The application follows a modular client-server architecture.

```mermaid
flowchart TD
    A[Citizens] --> F[React Frontend]
    B[Administrators] --> F
    C[Authorities] --> F

    F --> G[FastAPI Backend]

    G --> H[Authentication and RBAC]
    G --> I[Hazard Reporting]
    G --> J[Community Verification]
    G --> K[Duplicate Detection]
    G --> L[Severity Calculation]
    G --> M[Admin Management]

    I --> N[AI Processing Service]
    N --> O[YOLO Object Detection]
    N --> P[Image Similarity]

    G --> Q[(PostgreSQL + PostGIS)]
    I --> R[Image Storage]
    F --> S[Leaflet + OpenStreetMap]
```

---

## 🔄 Application Workflow

```mermaid
flowchart TD
    A([Start]) --> B[Citizen Login]
    B --> C[Upload Hazard Image]
    C --> D[Capture GPS Location]
    D --> E[Submit Hazard Report]
    E --> F[AI Image Analysis]
    F --> G[Hazard Detection]
    G --> H[Duplicate Detection]
    H --> I[Severity Calculation]
    I --> J[Community Verification]
    J --> K[Admin Review]
    K --> L{Verified?}
    L -->|Yes| M[Assign to Authority]
    L -->|No| N[Reject with Reason]
    M --> O[Work in Progress]
    O --> P[Resolve Hazard]
    P --> Q[Update Citizen]
    N --> Q
    Q --> R([End])
```

---

## 📁 Project Structure

The project will be organized into separate frontend, backend and AI components.

```text
AI-Road-Hazard-Reporting-System/
│
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── database/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── services/
│   │   ├── ai/
│   │   ├── utils/
│   │   └── tests/
│   ├── uploads/
│   ├── requirements.txt
│   └── README.md
│
├── frontend/
│   ├── public/
│   ├── src/
│   │   ├── components/
│   │   ├── pages/
│   │   ├── services/
│   │   ├── hooks/
│   │   ├── context/
│   │   ├── routes/
│   │   └── utils/
│   └── package.json
│
├── ai-model/
│   ├── datasets/
│   ├── models/
│   ├── training/
│   ├── inference/
│   └── evaluation/
│
├── docs/
│   ├── PROJECT_REQUIREMENTS.md
│   ├── SYSTEM_ARCHITECTURE.md
│   ├── DATABASE_DESIGN.md
│   └── DEVELOPMENT_PROGRESS.md
│
├── .gitignore
└── README.md
```

*Note: This is the proposed structure. The final folder organization may evolve during implementation.*

---

## 👥 User Roles

| Role | Responsibilities |
|---|---|
| Citizen | Report hazards, upload images, verify incidents and track reports |
| Administrator | Manage users, review reports, verify incidents and monitor analytics |
| Authority | Handle assigned incidents, update progress and resolve hazards |

---

## 🚀 Development Roadmap

The application is being developed in the following phases:

- [ ] Requirement Analysis and System Architecture
- [ ] Database Design and Configuration
- [ ] Backend Initialization
- [ ] User Authentication and Authorization
- [ ] Road Hazard Reporting APIs
- [ ] Image Upload and Storage
- [ ] AI-Based Hazard Detection
- [ ] Duplicate Report Detection
- [ ] Geospatial Integration
- [ ] Community-Based Verification
- [ ] Severity and Priority Calculation
- [ ] Authority and Admin Management
- [ ] Analytics APIs
- [ ] Backend Integration and Testing
- [ ] React Frontend Development
- [ ] Dashboard Development
- [ ] Interactive Map Integration
- [ ] Complete System Integration
- [ ] End-to-End Testing
- [ ] Deployment and Documentation

---

## 🧪 Running the ML Data & Annotation Pipeline (A01–A02)

Using Python `3.12.12` in `ml/.venv` (`Set-Location "E:\BE PROJECT"`):

```powershell
# 1. Convert, deduplicate, and audit approved raw datasets into ml/data/interim/
.\ml\.venv\Scripts\python.exe ml\scripts\convert_voc_to_yolo.py
.\ml\.venv\Scripts\python.exe ml\scripts\audit_dataset.py

# 2. Fetch open-licensed Wikimedia candidates, strip EXIF/GPS & privacy-blur faces/plates
.\ml\.venv\Scripts\python.exe ml\scripts\fetch_wikimedia.py
.\ml\.venv\Scripts\python.exe ml\scripts\ingest_public_photos.py

# 3. Generate AI pre-labels (IDEA-Research/grounding-dino-base; marked pending_review)
.\ml\.venv\Scripts\python.exe ml\scripts\prelabel_candidates.py

# 4. Launch the lightweight local reviewer UI (or check status / apply batch decisions)
.\ml\.venv\Scripts\python.exe ml\scripts\review_annotations.py --status
.\ml\.venv\Scripts\python.exe ml\scripts\review_annotations.py --serve --port 8765

# 5. Unify processed leak-free splits (70/15/15 + source-isolated external_test) and readiness gate
.\ml\.venv\Scripts\python.exe ml\scripts\prepare_a02_dataset.py

# 6. Verify tests and lint
.\ml\.venv\Scripts\python.exe -m pytest -v ml\tests
.\ml\.venv\Scripts\ruff.exe check ml\scripts ml\tests
```

---

## 🔐 Security Considerations

- Secure password hashing.
- JWT-based authentication.
- Role-based access control.
- Input validation.
- Secure image upload handling.
- Environment variable configuration.
- Protected API endpoints.
- Audit logging.
- Prevention of unauthorized report modification.

---

## 🎓 Project Information

**Project:** AI-Based Road Hazard Reporting and Verification System

**Degree:** Bachelor of Engineering (B.E.)

**Branch:** Computer Engineering

**Project Type:** Final Year Project

**Domain:** Artificial Intelligence and Web Development

**Institution:** PVG's College of Engineering, Technology and Management, Pune

---

## 🌟 Expected Outcome

The proposed system aims to provide an intelligent and centralized solution for identifying, reporting, verifying and managing road infrastructure hazards.

By combining AI-powered image analysis, GPS integration, duplicate detection and community participation, the platform aims to improve road safety, reduce reporting inefficiencies and support authorities in managing infrastructure problems effectively.

---

## 📌 Project Status

**Currently in Development.**

Features, integrations and model performance will be updated as implementation and testing progress.

---

## 📄 License

License to be decided.

---

<p align="center">
  <strong>Building Smarter Roads Through Artificial Intelligence 🚧</strong>
</p>

<p align="center">
  Made as a B.E. Computer Engineering Final Year Project.
</p>
