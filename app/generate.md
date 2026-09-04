```text
POST /api/reports/{source}/generate
              ↓
          FastAPI Router
              ↓
       ReportRegistry.get(source)
              ↓
         找到对应 Service
              ↓
           Repository
              ↓
          原始数据库数据
              ↓
           Analytics
              ↓
          确定性统计结果
              ↓
          ReportInput
              ↓
             Agent
          ↙         ↘
   不需要搜索      Web Search
                     ↓
              SearchResult[]
                     ↓
               S1 / S2 / S3
          ↘         ↙
         Structured Output
              ↓
       Evidence Validator
              ↓
         ReportResponse
              ↓
            Mapper
              ↓
           ReportIR
              ↓
       generated_reports
              ↓
       返回 ReportResponse
```