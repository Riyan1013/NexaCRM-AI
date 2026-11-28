# 02. System Architecture and Technical Design

**Project:** NexaCRM AI  
**Subtitle:** AI-Powered Customer Relationship Management & Intelligence Platform  
**Document Type:** System Architecture and Technical Design  
**Status:** Pre-Development Design

---

## 1. Introduction

NexaCRM AI is a standalone, AI-powered Customer Relationship Management (CRM) platform designed to integrate with WooCommerce stores.

The platform centralizes customer and order information, provides customer analytics, and uses artificial intelligence to generate actionable business insights and personalized communication recommendations.

The system follows a three-tier architecture consisting of a presentation layer, an application layer, and a data layer. It also integrates with external services, including the WooCommerce REST API and Google Gemini API.

## 2. Architecture Overview

The proposed architecture separates the frontend, backend, database, and external integrations to improve maintainability, security, scalability, and ease of development.

The major architectural components are:

1. **Presentation Layer** – Provides the user interface and dashboard.
2. **Application Layer** – Handles API requests, business logic, synchronization, analytics, and AI processing.
3. **Data Layer** – Stores customer, order, product, and analytical data.
4. **External Services Layer** – Connects the application to WooCommerce and Google Gemini.

The frontend communicates with the backend through REST APIs. The backend manages all database operations and external API communications.

## 3. Technology Stack

| Component              | Technology                        | Purpose                                   |
| ---------------------- | --------------------------------- | ----------------------------------------- |
| Frontend               | Next.js                           | Web application and user interface        |
| Programming Language   | TypeScript                        | Frontend development                      |
| Styling                | Tailwind CSS                      | Responsive interface design               |
| Backend                | Python + FastAPI                  | API development and application logic     |
| Database               | Supabase PostgreSQL               | Persistent data storage                   |
| E-commerce Integration | WooCommerce REST API v3           | Customer, product, and order retrieval    |
| AI Integration         | Google Gemini API                 | Customer intelligence and recommendations |
| Frontend Deployment    | Vercel                            | Frontend hosting                          |
| Backend Deployment     | Render                            | Backend hosting                           |
| Version Control        | Git and GitHub                    | Source code management                    |
| Testing                | Pytest and frontend testing tools | Application quality assurance             |

## 4. Presentation Layer

**Technology:** Next.js, TypeScript, and Tailwind CSS

The presentation layer is responsible for providing the interface through which users interact with NexaCRM AI.

### 4.1 Main Interface Modules

- **Dashboard:** Displays an overview of business performance, customers, orders, and important metrics.
- **Customer Management:** Provides customer listings, search, filtering, customer profiles, and purchase history.
- **Order Management:** Displays imported WooCommerce orders, order details, statuses, and associated customers.
- **Customer Analytics:** Presents customer spending patterns, purchasing frequency, customer activity, and customer segments.
- **AI Customer Intelligence:** Displays AI-generated insights, customer observations, and recommended business actions.
- **AI Communication Assistant:** Generates personalized communication drafts for customers, subject to human review.

### 4.2 Frontend Responsibilities

- Display information retrieved from backend APIs.
- Provide interactive dashboards and management interfaces.
- Submit user requests to the backend.
- Display synchronization status and error messages.
- Present AI-generated insights and recommendations.

The frontend will not directly communicate with WooCommerce or Gemini using secret API credentials.

## 5. Application Layer

**Technology:** Python and FastAPI

The application layer serves as the central processing component of NexaCRM AI. It receives requests from the frontend, executes business logic, communicates with external services, and manages database operations.

### 5.1 REST API Layer

The REST API layer exposes endpoints that allow the frontend to communicate with the backend.

Its responsibilities include:

- Handling incoming HTTP requests.
- Validating request data.
- Returning structured responses.
- Managing API errors.
- Applying authentication and access-control rules.

### 5.2 Business Logic Layer

This component contains the core application rules and processing logic.

Its responsibilities include:

- Processing customer and order information.
- Coordinating database operations.
- Applying validation and data consistency rules.
- Managing customer-related operations.
- Coordinating the analytics and AI services.

### 5.3 WooCommerce Synchronization Service

This service connects NexaCRM AI to WooCommerce through its REST API.

Its responsibilities include:

- Establishing authenticated API connections.
- Retrieving customer, product, and order records.
- Handling paginated API responses.
- Mapping WooCommerce data to the CRM data model.
- Preventing duplicate imports using external identifiers.
- Recording synchronization results and errors.

The initial implementation will use manual synchronization.

WooCommerce remains the source of truth. NexaCRM AI will import data without modifying the original WooCommerce records.

### 5.4 Customer Analytics Engine

The analytics engine calculates customer-related metrics using the information stored in the database.

Its responsibilities include:

- Calculating customer order counts.
- Calculating total customer spending.
- Determining purchase recency.
- Identifying repeat and inactive customers.
- Identifying high-value customers.
- Generating customer segments using RFM-style analysis.

The backend will calculate numerical metrics deterministically rather than relying on AI to estimate financial information.

### 5.5 AI Intelligence Service

This service connects the backend to the Google Gemini API.

Its responsibilities include:

- Interpreting calculated customer analytics.
- Identifying meaningful customer behavior patterns.
- Generating business insights.
- Recommending customer engagement actions.
- Answering supported natural-language business questions.
- Drafting personalized customer communications.

Customer metrics will be calculated by the backend before being passed to the AI service.

Data sent to Gemini will be minimized and anonymized or synthetic. Real customer personally identifiable information will not be sent to the AI service.

AI-generated communication drafts will require human review and approval before any message is sent.

## 6. Data Layer

**Technology:** Supabase PostgreSQL

The data layer provides persistent storage for information used by NexaCRM AI.

Supabase will host the PostgreSQL database.

### 6.1 Main Data Entities

The initial database design will include the following entities:

| Entity      | Description                                             |
| ----------- | ------------------------------------------------------- |
| Customers   | Stores registered and imported customer information     |
| Products    | Stores product information retrieved from WooCommerce   |
| Orders      | Stores imported order records                           |
| Order Items | Stores individual products and quantities within orders |
| Sync Logs   | Records synchronization activities and results          |
| AI Insights | Stores generated customer insights and recommendations  |

The detailed table structures, relationships, constraints, and indexes will be defined in the separate Database Design document.

### 6.2 Data Management Principles

- WooCommerce will remain the source of truth for imported e-commerce records.
- External WooCommerce IDs will be maintained to support reliable synchronization.
- Database relationships will maintain consistency between customers, orders, and order items.
- Duplicate imports will be prevented through appropriate identifiers and database constraints.
- Guest checkout orders will also be considered when processing customer information.

## 7. External Services Layer

NexaCRM AI integrates with two primary external services.

### 7.1 WooCommerce REST API v3

WooCommerce provides the e-commerce data used by the CRM.

The application will retrieve information through endpoints such as:

| Endpoint                        | Purpose                         |
| ------------------------------- | ------------------------------- |
| `/wp-json/wc/v3/customers`      | Retrieve registered customers   |
| `/wp-json/wc/v3/customers/{id}` | Retrieve an individual customer |
| `/wp-json/wc/v3/products`       | Retrieve products               |
| `/wp-json/wc/v3/orders`         | Retrieve orders                 |
| `/wp-json/wc/v3/orders/{id}`    | Retrieve an individual order    |

The integration will initially use read-only API credentials.

Guest checkout information will be obtained from order billing details where appropriate because the WooCommerce customers endpoint primarily lists registered customer accounts.

### 7.2 Google Gemini API

Google Gemini provides the AI capabilities used by NexaCRM AI.

The backend will send selected analytical information and supported prompts to Gemini.

The API will be used for:

- Customer behavior interpretation.
- Business insight generation.
- Customer engagement recommendations.
- Natural-language business analysis.
- Personalized communication drafts.

The backend will validate and process AI responses before returning them to the frontend.

## 8. Core Data Flow

### 8.1 WooCommerce Data Synchronization

The initial synchronization process follows these steps:

1. The user initiates synchronization from the CRM dashboard.
2. The frontend sends a synchronization request to the FastAPI backend.
3. The backend authenticates with the WooCommerce REST API.
4. The synchronization service retrieves customer, product, and order records.
5. Retrieved records are validated and mapped to the CRM data model.
6. The backend identifies existing records using external WooCommerce IDs.
7. New and updated records are processed and stored in Supabase PostgreSQL.
8. The backend records the synchronization result.
9. The frontend displays the updated information and synchronization status.

### 8.2 AI Customer Intelligence

The AI processing workflow follows these steps:

1. The user requests customer insights through the dashboard.
2. The backend retrieves the required customer and order information.
3. The analytics engine calculates customer metrics.
4. The backend minimizes and anonymizes the analytical data.
5. The AI Intelligence Service sends the prepared information to Gemini.
6. Gemini generates insights and recommendations.
7. The backend validates and processes the response.
8. The frontend displays the resulting insights to the user.

## 9. Security Architecture

Security will be implemented across the frontend, backend, database, and external integrations.

### 9.1 Credential Protection

- WooCommerce API credentials will be stored in backend environment variables.
- Gemini API keys will remain on the backend.
- Sensitive credentials will never be exposed in frontend code.
- Environment files containing secrets will be excluded from Git.

### 9.2 API Security

- Backend endpoints will implement appropriate request validation.
- Authentication and authorization will protect application access.
- External API requests will use authenticated connections.
- HTTPS will be used for deployed application communication.

### 9.3 Customer Data Protection

- Only necessary information will be processed.
- Sensitive customer information will not be unnecessarily shared with AI services.
- Synthetic data will be used for development and demonstration.
- AI-generated recommendations will remain subject to user review.

## 10. Error Handling and Reliability

The application will include error-handling mechanisms to improve reliability.

These include:

- Handling WooCommerce API connection failures.
- Handling authentication and authorization errors.
- Handling API rate limits and pagination.
- Validating imported records before database insertion.
- Recording synchronization errors.
- Handling database connection failures.
- Handling Gemini API errors and unavailable responses.
- Displaying understandable error messages to users.

Synchronization failures should be recorded so that users can identify unsuccessful operations and retry them when appropriate.

## 11. Deployment Architecture

The application will use separate hosting services for its frontend and backend.

| Component              | Deployment Platform |
| ---------------------- | ------------------- |
| Next.js Frontend       | Vercel              |
| FastAPI Backend        | Render              |
| PostgreSQL Database    | Supabase            |
| Source Code Repository | GitHub              |

### Deployment Workflow

1. Source code is maintained in GitHub.
2. The frontend is deployed through Vercel.
3. The FastAPI backend is deployed through Render.
4. Supabase hosts the PostgreSQL database.
5. Backend environment variables store the required API credentials and connection settings.
6. The frontend communicates with the deployed backend through its configured API URL.

The initial deployment will target available free-tier services. Service limitations, including possible backend cold starts, will be considered during testing and demonstration.

## 12. Architecture Principles

The system will follow these principles throughout development:

1. **Separation of Concerns:** Frontend, backend, database, and external integrations will have clearly defined responsibilities.
2. **Modularity:** Application functionality will be organized into independent, maintainable components.
3. **Data Integrity:** WooCommerce records will be imported using stable external identifiers to prevent duplication.
4. **Security by Design:** API credentials and sensitive operations will remain on the backend.
5. **AI-Assisted Intelligence:** AI will interpret calculated information rather than replace deterministic business logic.
6. **Human Oversight:** AI-generated customer communications will require human approval.
7. **Cost Efficiency:** The implementation will prioritize available free-tier services.
8. **Extensibility:** The architecture will allow additional integrations and capabilities in future versions.

## 13. Architecture Diagrams

The following diagrams provide visual representations of the NexaCRM AI architecture, integration workflows, and AI processing pipeline.

### 13.1 Overall System Architecture

This diagram illustrates the relationship between the presentation, application, and data layers, including external integrations.

![NexaCRM AI System Architecture](./diagrams/01-system-architecture.svg)

### 13.2 WooCommerce Synchronization Workflow

This diagram illustrates the manual, one-way synchronization process between WooCommerce and NexaCRM AI, including data validation, duplicate prevention, and database storage.

![WooCommerce Synchronization Workflow](./diagrams/02-woocommerce-sync-flow.svg)

### 13.3 AI Customer Intelligence Workflow

This diagram illustrates how customer data is analyzed, anonymized, processed through Google Gemini, and converted into actionable insights subject to human review.

![AI Customer Intelligence Workflow](./diagrams/03-ai-agent-workflow.svg)

## 14. Conclusion

NexaCRM AI uses a modular three-tier architecture that separates the presentation, application, and data layers while integrating external e-commerce and AI services.

This architecture provides a foundation for centralized customer management, reliable WooCommerce synchronization, deterministic customer analytics, and AI-assisted business intelligence.

The proposed design prioritizes maintainability, security, data integrity, cost efficiency, and future extensibility while keeping the initial implementation achievable within the hackathon scope.
